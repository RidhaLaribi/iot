"""Fog : reçoit les mesures de l'Edge (MQTT), prévoit T max et HR max sur 2 h, publie la
prévision (MQTT, retenue), transmet les mesures au Cloud (REST, avec tampon si coupure)
et récupère la dernière version du modèle (GET /api/modele/latest)."""
import json, os, queue, threading, time, hashlib, logging
from datetime import datetime
import lightgbm as lgb
import numpy as np
import paho.mqtt.client as mqtt
import requests
import features as F

MQTT_HOST = os.getenv("MQTT_HOST", "mosquitto")
MQTT_PORT = int(os.getenv("MQTT_PORT", "1883"))
MQTT_USER = os.getenv("MQTT_USER", "")
MQTT_PASS = os.getenv("MQTT_PASS", "")
TEAM = os.getenv("TEAM", "equipe24")
CLOUD_URL = os.getenv("CLOUD_URL", "http://cloud:8000")
MODEL_DIR = os.getenv("MODEL_DIR", "model")
WARMUP_CSV = os.getenv("WARMUP_CSV", "")          # historique 24 h rejoué au démarrage (facultatif)
CHECK_MODEL_S = int(os.getenv("CHECK_MODEL_S", "300"))
T_ALERT1, T_ALERT2, RH_ALERT = 27.0, 30.0, 90.0   # seuils agronomiques (réglables)
LUX_PER_PAR = 54.0                                  # LDR : lux / 54 ≈ PAR solaire

TOPIC_IN = f"m2i2a/{TEAM}/edge/+/mesures"
TOPIC_OUT = "m2i2a/{team}/fog/{serre}/prevision"
log = logging.getLogger("fog")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")

models = {}
model_version = "local-1"
hist = {}                      # un historique par serre
cloud_q = queue.Queue(maxsize=5000)   # tampon si le Cloud est injoignable
lock = threading.Lock()


def load_models():
    models["tmax"] = lgb.Booster(model_file=os.path.join(MODEL_DIR, "model_tmax.txt"))
    models["rhmax"] = lgb.Booster(model_file=os.path.join(MODEL_DIR, "model_rhmax.txt"))


def warmup(h):
    """Pré-remplit l'historique avec 24 h de mesures rejouées (CSV : T,RH,L)."""
    if not WARMUP_CSV or not os.path.exists(WARMUP_CSV):
        return
    import csv
    rows = list(csv.DictReader(open(WARMUP_CSV)))[-288:]
    for r in rows:
        h.push(float(r["T"]), float(r["RH"]), float(r["L"]))
    log.info("historique pré-rempli : %d lectures rejouées", len(rows))


def etat_global(tmax, rhmax, h90):
    # Seuils provisoires : chaleur = seuils agronomiques ; HR max prévue >= 90 % -> MOYEN ; humidité cumulée = heures cumulées à HR >= 90 % sur 24 h,
    # calibrées sur la distribution du jeu AGC (quartile supérieur ~ 8 h, décile supérieur ~ 12 h), provisoires.
    if tmax >= T_ALERT2 or h90 >= 12:
        return "MAUVAIS"
    if tmax >= T_ALERT1 or rhmax >= RH_ALERT or h90 >= 8:
        return "MOYEN"
    return "BON"


def on_message(client, userdata, msg):
    t0 = time.perf_counter()
    try:
        m = json.loads(msg.payload)
        serre = msg.topic.split("/")[3]
        t, rh = float(m["t"]), float(m["h"])
        par = float(m["lux"]) / LUX_PER_PAR if "lux" in m else float(m["par"])
        hour = float(m["hour"]) if "hour" in m else datetime.now().hour + datetime.now().minute / 60
    except Exception as e:
        log.warning("message ignoré (%s) : %r", e, msg.payload[:80])
        return
    with lock:
        h = hist.setdefault(serre, F.History())
        if h.count == 0:
            warmup(h)
        h.push(t, rh, par)
        x = F.build(h, hour)
        out = {"serre": serre, "seq": m.get("seq"), "ts": m.get("ts"), "model": model_version, "warm": x is not None}
        if x is not None:
            arr = np.asarray([x])
            # les modèles prédisent l'écart (max sur 2 h) - (valeur actuelle), comme gh_forecast() en C
            out["t_max_2h"] = round(x[0] + float(models["tmax"].predict(arr)[0]), 2)
            out["rh_max_2h"] = round(min(100.0, x[6] + float(models["rhmax"].predict(arr)[0])), 2)
            out["h90_24h"] = round(F.hours_above(h), 2)
            out["alerte_chaleur"] = 2 if out["t_max_2h"] >= T_ALERT2 else (1 if out["t_max_2h"] >= T_ALERT1 else 0)
            out["alerte_humidite"] = int(out["rh_max_2h"] >= RH_ALERT)
            out["etat"] = etat_global(out["t_max_2h"], out["rh_max_2h"], out["h90_24h"])
        else:
            out["etat"] = "ATTENTE"   # moins de 24 h d'historique : pas de prévision
            out["n_lectures"] = h.count
    out["lat_fog_ms"] = round((time.perf_counter() - t0) * 1000, 2)
    client.publish(TOPIC_OUT.format(team=TEAM, serre=serre), json.dumps(out), qos=1, retain=True)
    try:
        cloud_q.put_nowait({"serre": serre, "mesure": m, "prevision": out})
    except queue.Full:
        log.warning("tampon plein : mesure la plus ancienne perdue"); cloud_q.get_nowait(); cloud_q.put_nowait({"serre": serre, "mesure": m, "prevision": out})


def cloud_sender():
    """Envoie les mesures au Cloud ; en cas de coupure, garde en tampon et réessaie."""
    while True:
        item = cloud_q.get()
        while True:
            try:
                requests.post(f"{CLOUD_URL}/api/mesures", json=item, timeout=3).raise_for_status()
                break
            except Exception:
                time.sleep(2)   # Cloud injoignable : le Fog continue de prévoir localement


def model_updater():
    """Interroge le Cloud : nouvelle version du modèle ? (GET /api/modele/latest)"""
    global model_version
    while True:
        try:
            info = requests.get(f"{CLOUD_URL}/api/modele/latest", timeout=3).json()
            if info["version"] != model_version:
                tmp = {}
                for name in ("tmax", "rhmax"):
                    r = requests.get(f"{CLOUD_URL}/api/modele/latest/{name}", timeout=10); r.raise_for_status()
                    if hashlib.sha256(r.content).hexdigest() != info["sha256"][name]:
                        raise ValueError("somme de contrôle incorrecte")
                    tmp[name] = r.content
                for name, data in tmp.items():
                    open(os.path.join(MODEL_DIR, f"model_{name}.txt"), "wb").write(data)
                with lock:
                    load_models(); model_version = info["version"]
                log.info("modèle mis à jour : %s", model_version)
        except Exception as e:
            log.info("vérification du modèle impossible (%s)", e)
        time.sleep(CHECK_MODEL_S)


def main():
    load_models()
    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"fog-{TEAM}")
    if MQTT_USER:
        c.username_pw_set(MQTT_USER, MQTT_PASS)
    c.on_message = on_message
    c.on_connect = lambda cl, u, f, rc, p=None: (cl.subscribe(TOPIC_IN, qos=1), log.info("abonné à %s", TOPIC_IN))
    c.connect(MQTT_HOST, MQTT_PORT, keepalive=30)
    threading.Thread(target=cloud_sender, daemon=True).start()
    threading.Thread(target=model_updater, daemon=True).start()
    c.loop_forever()


if __name__ == "__main__":
    main()
