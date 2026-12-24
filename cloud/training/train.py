"""Entraînement côté Cloud : modèle de référence et modèle avancé, validation stricte,
puis publication d'une nouvelle version du modèle servie au Fog (GET /api/modele/latest).

  python train.py --data data/dataset.csv.gz --models ../models

Validation stricte : la serre i est testée sur le bloc de temps i (6 blocs) ; l'entraînement
utilise les 5 autres serres, hors de ce bloc élargi d'un jour de chaque côté (pas de fuite
par une serre voisine au même moment). Les modèles prédisent l'écart
(maximum sur 2 h) - (valeur actuelle) ; la prévision = valeur actuelle + écart."""
import argparse, json, os, time, datetime
import numpy as np
import pandas as pd
import lightgbm as lgb
from sklearn.linear_model import Ridge
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from build_dataset import FEATURES, SERRES

LGB_PARAMS = dict(objective="regression_l1", num_leaves=15, learning_rate=0.05, n_estimators=150,
                  min_child_samples=100, subsample=0.8, subsample_freq=1, colsample_bytree=0.9,
                  random_state=0, verbose=-1, n_jobs=2)
SEUIL = 27.0


def folds(d):
    t0, t1 = d.timestamp.min(), d.timestamp.max(); edges = pd.date_range(t0, t1, periods=7)
    for i, serre in enumerate(SERRES):
        a, b = edges[i], edges[i + 1]
        test = (d.compartment == serre) & (d.timestamp >= a) & (d.timestamp < b)
        gap = (d.timestamp >= a - pd.Timedelta("1D")) & (d.timestamp < b + pd.Timedelta("1D"))
        train = (d.compartment != serre) & ~gap
        yield serre, train.values, test.values


def alert_scores(now, y, p):
    real, pred = y >= SEUIL, p >= SEUIL
    tp = int((real & pred).sum())
    early = (now < SEUIL) & real          # dépassement à venir alors que T actuelle < 27 °C
    return dict(rappel=tp / max(1, real.sum()), precision=tp / max(1, pred.sum()),
                detection_anticipee=int((early & pred).sum()) / max(1, early.sum()), n_evenements=int(real.sum()))


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--data", required=True); ap.add_argument("--models", default="../models")
    ap.add_argument("--out", default="results"); a = ap.parse_args(); os.makedirs(a.out, exist_ok=True)
    d = pd.read_csv(a.data, parse_dates=["timestamp"])
    X = d[FEATURES].values.astype(np.float32)
    nowT, nowH = d["T_now"].values, d["RH_now"].values
    yT, yH = d["y_T_max_next2h"].values, d["y_RH_max_next2h"].values
    preds = {m: (np.full(len(d), np.nan), np.full(len(d), np.nan)) for m in ("persistance", "regression_lineaire", "lightgbm")}
    testmask = np.zeros(len(d), bool); t0 = time.time()
    for serre, tr, te in folds(d):
        testmask |= te
        preds["persistance"][0][te], preds["persistance"][1][te] = nowT[te], nowH[te]
        for k, (now, y) in enumerate(((nowT, yT), (nowH, yH))):
            r = make_pipeline(StandardScaler(), Ridge(alpha=1.0)).fit(X[tr], (y - now)[tr]); preds["regression_lineaire"][k][te] = now[te] + r.predict(X[te])
            g = lgb.LGBMRegressor(**LGB_PARAMS).fit(X[tr], (y - now)[tr]); preds["lightgbm"][k][te] = now[te] + g.predict(X[te])
        print(f"  pli {serre:14s} : {tr.sum():6d} lignes d'entraînement, {te.sum():5d} de test")
    res = {"n_lignes": int(len(d)), "n_test": int(testmask.sum()), "modeles": {}}
    for m, (pT, pH) in preds.items():
        pH = np.clip(pH, 0, 100); s = testmask
        res["modeles"][m] = dict(mae_T=float(np.abs(pT[s] - yT[s]).mean()), mae_RH=float(np.abs(pH[s] - yH[s]).mean()),
                                 **alert_scores(nowT[s], yT[s], pT[s]))
    print(json.dumps(res, indent=1)); print(f"validation : {time.time() - t0:.0f} s")
    # Modèle final : toutes les données, puis publication d'une nouvelle version pour le Fog
    version = "cloud-" + datetime.date.today().isoformat()
    os.makedirs(a.models, exist_ok=True)
    for name, now, y in (("tmax", nowT, yT), ("rhmax", nowH, yH)):
        g = lgb.LGBMRegressor(**LGB_PARAMS).fit(X, y - now)
        g.booster_.save_model(os.path.join(a.models, f"model_{name}.txt"))
    open(os.path.join(a.models, "VERSION"), "w").write(version + "\n")
    res["version_publiee"] = version; res["parametres_lightgbm"] = LGB_PARAMS
    json.dump(res, open(os.path.join(a.out, "validation.json"), "w"), indent=1, ensure_ascii=False)
    print("version publiée :", version)


if __name__ == "__main__":
    main()
