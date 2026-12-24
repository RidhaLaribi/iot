"""Cloud (premier jet) : API REST FastAPI + base SQLite.
POST /api/mesures        reçoit mesure + prévision du Fog
GET  /api/mesures        dernières lignes (pour le tableau de bord)
GET  /api/modele/latest  version courante du modèle (+ sommes de contrôle)
GET  /api/modele/latest/{tmax|rhmax}  fichier du modèle"""
import hashlib, json, os, sqlite3, time
from fastapi import FastAPI, HTTPException
from fastapi.responses import Response

DB = os.getenv("DB_PATH", "cloud.db")
MODELS = os.getenv("MODELS_DIR", "models")
app = FastAPI(title="Greenhouse AI Health Advisor – Cloud")


def db():
    c = sqlite3.connect(DB)
    c.execute("CREATE TABLE IF NOT EXISTS mesures (id INTEGER PRIMARY KEY, recu REAL, serre TEXT, mesure TEXT, prevision TEXT)")
    return c


@app.get("/health")
def health():
    return {"ok": True}


@app.post("/api/mesures")
def add(item: dict):
    with db() as c:
        c.execute("INSERT INTO mesures (recu, serre, mesure, prevision) VALUES (?,?,?,?)",
                  (time.time(), item.get("serre"), json.dumps(item.get("mesure")), json.dumps(item.get("prevision"))))
    return {"stored": True}


@app.get("/api/mesures")
def last(limit: int = 50):
    with db() as c:
        rows = c.execute("SELECT recu, serre, mesure, prevision FROM mesures ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [{"recu": r[0], "serre": r[1], "mesure": json.loads(r[2]), "prevision": json.loads(r[3])} for r in rows]


def _sha(name):
    return hashlib.sha256(open(os.path.join(MODELS, f"model_{name}.txt"), "rb").read()).hexdigest()


@app.get("/api/modele/latest")
def latest():
    version = open(os.path.join(MODELS, "VERSION")).read().strip() if os.path.exists(os.path.join(MODELS, "VERSION")) else "local-1"
    return {"version": version, "sha256": {n: _sha(n) for n in ("tmax", "rhmax")}}


@app.get("/api/modele/latest/{name}")
def model_file(name: str):
    if name not in ("tmax", "rhmax"):
        raise HTTPException(404)
    return Response(open(os.path.join(MODELS, f"model_{name}.txt"), "rb").read(), media_type="text/plain")
