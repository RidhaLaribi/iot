"""Nœud Edge émulé (option E de l'Annexe F.4) : rejoue une série de mesures vers le broker MQTT
et mesure le délai de bout en bout (publication -> prévision reçue). Usage :
  python node_emulator.py --host localhost --user edge24 --password <mot de passe> --series series_clean.csv.gz --n 200"""
import argparse, json, time, threading, gzip, csv
import paho.mqtt.client as mqtt
import numpy as np

ap = argparse.ArgumentParser()
ap.add_argument("--host", default="localhost"); ap.add_argument("--port", type=int, default=1883)
ap.add_argument("--team", default="equipe24"); ap.add_argument("--serre", default="serre1")
ap.add_argument("--series", required=True, help="CSV(.gz) timestamp,T,RH,L,compartment")
ap.add_argument("--comp", default="Reference"); ap.add_argument("--start", default="2020-01-20 00:00")
ap.add_argument("--warm", type=int, default=288, help="lectures envoyées pour remplir l'historique")
ap.add_argument("--n", type=int, default=200); ap.add_argument("--period", type=float, default=0.0)
ap.add_argument("--out", default="resultats.json")
ap.add_argument("--user", default=""); ap.add_argument("--password", default="")
ap.add_argument("--qos", type=int, default=1, choices=[0, 1], help="QoS de publication des mesures")
a = ap.parse_args()

op = gzip.open if a.series.endswith(".gz") else open
rows = [r for r in csv.DictReader(op(a.series, "rt")) if r["compartment"] == a.comp and r["timestamp"] >= a.start]
rows = rows[: a.warm + a.n]
pub = f"m2i2a/{a.team}/edge/{a.serre}/mesures"; sub = f"m2i2a/{a.team}/fog/{a.serre}/prevision"
got, t_sent = {}, {}
ev = threading.Event()

def on_msg(c, u, m):
    d = json.loads(m.payload)
    if d.get("seq") in t_sent and d["seq"] not in got:
        got[d["seq"]] = (time.perf_counter(), d); ev.set()

c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="node-emule")
c.on_message = on_msg
if a.user:
    c.username_pw_set(a.user, a.password)
c.connect(a.host, a.port); c.subscribe(sub, qos=1); c.loop_start(); time.sleep(0.5)
for i, r in enumerate(rows, 1):
    hh = int(r["timestamp"][11:13]) + int(r["timestamp"][14:16]) / 60
    msg = {"node": a.serre, "seq": i, "ts": r["timestamp"], "t": float(r["T"]), "h": float(r["RH"]),
           "lux": float(r["L"]) * 54.0, "soil": 55.0, "hour": hh}
    ev.clear(); t_sent[i] = time.perf_counter()
    c.publish(pub, json.dumps(msg), qos=a.qos)
    ev.wait(timeout=5)
    time.sleep(a.period)
c.loop_stop()
lat = np.array([(got[s][0] - t_sent[s]) * 1000 for s in got if s > a.warm])
out = {"envoyes": len(rows), "recus": len(got), "perdus": len(rows) - len(got),
       "latence_ms": {"moy": float(lat.mean()), "ecart_type": float(lat.std()), "p95": float(np.percentile(lat, 95)), "max": float(lat.max()), "n": int(len(lat))},
       "previsions": [{"seq": s, "ts": rows[s - 1]["timestamp"], **{k: got[s][1].get(k) for k in ("t_max_2h", "rh_max_2h", "etat", "lat_fog_ms", "model")}} for s in sorted(got)]}
json.dump(out, open(a.out, "w"), indent=1)
print(json.dumps({k: v for k, v in out.items() if k != "previsions"}, indent=1))
