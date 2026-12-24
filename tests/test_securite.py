"""Tests de sécurité du broker Mosquitto du Fog (exigence E5), avec des clients Python (option E de l'Annexe F.4).

  python tests/test_securite.py --host localhost --edge-pass <mdp edge24> --fog-pass <mdp fog24>

Vérifie : refus des connexions anonymes et des mauvais mots de passe ; respect des ACL
(un nœud Edge ne peut ni publier une fausse prévision, ni lire les mesures, ni écrire chez une autre équipe) ;
fonctionnement normal des échanges autorisés, en QoS 1."""
import argparse, json, time, uuid
import paho.mqtt.client as mqtt

ap = argparse.ArgumentParser()
ap.add_argument("--host", default="localhost"); ap.add_argument("--port", type=int, default=1883)
ap.add_argument("--edge-pass", required=True); ap.add_argument("--fog-pass", required=True)
ap.add_argument("--out", default="resultats_securite.json")
a = ap.parse_args()
BASE = "m2i2a/equipe24"
MES, PREV = f"{BASE}/edge/serre1/mesures", f"{BASE}/fog/serre1/prevision"


def client(user=None, pwd=None):
    # MQTT v5 : le broker renvoie un code de refus explicite (0x87 « Not authorized ») quand l'ACL bloque
    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="test-" + uuid.uuid4().hex[:8], protocol=mqtt.MQTTv5)
    if user is not None:
        c.username_pw_set(user, pwd)
    c.box = {"rc": None, "msgs": [], "puback": {}, "suback": None}
    c.on_connect = lambda cl, u, f, rc, p=None: cl.box.__setitem__("rc", rc)
    c.on_message = lambda cl, u, m: cl.box["msgs"].append((m.topic, m.payload.decode()))
    c.on_publish = lambda cl, u, mid, rc, p=None: cl.box["puback"].__setitem__(mid, rc)
    c.on_subscribe = lambda cl, u, mid, rcs, p=None: cl.box.__setitem__("suback", rcs[0])
    return c


def connect(user=None, pwd=None):
    c = client(user, pwd)
    try:
        c.connect(a.host, a.port, keepalive=10)
    except Exception as e:
        return c, f"exception {e}"
    c.loop_start(); t0 = time.time()
    while c.box["rc"] is None and time.time() - t0 < 5:
        time.sleep(0.05)
    return c, c.box["rc"]


def ok_rc(rc):
    return rc is not None and not isinstance(rc, str) and not rc.is_failure


def publish(user, pwd, topic, sub_user=None, sub_pwd=None):
    """Publie en QoS 1 ; renvoie (code de l'accusé PUBACK, message reçu par l'abonné ?)."""
    s = None
    if sub_user:
        s, _ = connect(sub_user, sub_pwd); s.subscribe(topic, qos=1); time.sleep(0.5)
    p, _ = connect(user, pwd); mark = uuid.uuid4().hex
    info = p.publish(topic, json.dumps({"test": mark}), qos=1); info.wait_for_publish(3); time.sleep(0.8)
    rc = p.box["puback"].get(info.mid)
    got = s is not None and any(mark in m for _, m in s.box["msgs"])
    for c in (s, p):
        if c: c.loop_stop(); c.disconnect()
    return str(rc), got


def subscribe(user, pwd, topic):
    c, _ = connect(user, pwd); c.subscribe(topic, qos=1); t0 = time.time()
    while c.box["suback"] is None and time.time() - t0 < 3:
        time.sleep(0.05)
    rc = c.box["suback"]; c.loop_stop(); c.disconnect(); return str(rc)


results = []
def check(name, expected, observed, detail=""):
    results.append({"test": name, "attendu": expected, "observe": observed, "resultat": "OK" if expected == observed else "ECHEC", "detail": str(detail)})

def conn_test(name, user, pwd, expected):
    c, rc = connect(user, pwd); check(name, expected, "acceptée" if ok_rc(rc) else "refusée", rc); c.loop_stop(); c.disconnect()

conn_test("Connexion anonyme", None, None, "refusée")
conn_test("Mot de passe incorrect (edge24)", "edge24", "mauvais-mot-de-passe", "refusée")
conn_test("Utilisateur inconnu", "inconnu", "x", "refusée")
conn_test("edge24, bon mot de passe", "edge24", a.edge_pass, "acceptée")
conn_test("fog24, bon mot de passe", "fog24", a.fog_pass, "acceptée")

E, F = ("edge24", a.edge_pass), ("fog24", a.fog_pass)
rc, got = publish(*E, MES, *F); check("edge24 publie une mesure (reçue par fog24)", "autorisé", "autorisé" if got else "bloqué", f"PUBACK={rc}")
rc, got = publish(*F, PREV, *E); check("fog24 publie une prévision (reçue par edge24)", "autorisé", "autorisé" if got else "bloqué", f"PUBACK={rc}")
rc, got = publish(*E, PREV, *E); check("edge24 publie une fausse prévision", "bloqué", "autorisé" if got else "bloqué", f"PUBACK={rc}")
rc, got = publish(*F, MES, *F); check("fog24 publie une fausse mesure", "bloqué", "autorisé" if got else "bloqué", f"PUBACK={rc}")
rc, _ = publish(*E, "m2i2a/equipe25/edge/serre1/mesures"); check("edge24 écrit chez une autre équipe", "bloqué", "bloqué" if "authori" in rc.lower() else "autorisé", f"PUBACK={rc}")
# Lecture : Mosquitto accepte l'abonnement mais ne remet pas les messages interdits en lecture.
rc, got = publish(*E, MES, *E); check("edge24 tente de lire les mesures (espionnage)", "bloqué", "autorisé" if got else "bloqué", "message non remis à l'abonné" if not got else "message remis")
s_, _ = connect(*E); s_.subscribe(f"{BASE}/#", qos=1); time.sleep(0.5)
p_, _ = connect(*E); mark = uuid.uuid4().hex
p_.publish(MES, json.dumps({"test": mark}), qos=1).wait_for_publish(3); time.sleep(0.8)
got = any(mark in m for _, m in s_.box["msgs"])
for c_ in (s_, p_): c_.loop_stop(); c_.disconnect()
check("edge24 s'abonne à tous les topics de l'équipe (lecture des mesures)", "bloqué", "autorisé" if got else "bloqué", "message du test non remis" if not got else "message du test remis")

w = max(len(r["test"]) for r in results)
for r in results:
    print(f'{r["resultat"]:5s} | {r["test"]:{w}s} | attendu : {r["attendu"]:8s} | observé : {r["observe"]:8s} | {r["detail"]}')
n = sum(r["resultat"] == "OK" for r in results)
print(f"\n{n}/{len(results)} tests conformes")
json.dump(results, open(a.out, "w"), indent=1, ensure_ascii=False)
