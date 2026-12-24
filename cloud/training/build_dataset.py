"""Construit le jeu d'entraînement de la prévision à 2 h à partir de l'archive
Autonomous Greenhouse Challenge, 2e édition (fichiers <serre>/GreenhouseClimate.csv).

  python build_dataset.py --agc <dossier de l'archive extraite> --out data/

Sorties : series_clean.csv.gz (T, HR, lumière par serre, pas de 5 min) et dataset.csv.gz
(26 variables X + 2 cibles Y). Les variables sont calculées exactement comme dans le Fog
(fog/inference/features.py), à partir du passé seulement : aucune fuite d'information future."""
import argparse, os
import numpy as np
import pandas as pd

SERRES = ["AICU", "Automatoes", "Digilog", "IUACAAS", "Reference", "TheAutomators"]
FEATURES = ["T_now", "T_d15", "T_d30", "T_d60", "T_d120", "T_mean60",
            "RH_now", "RH_d15", "RH_d30", "RH_d60", "RH_d120", "RH_mean60",
            "L_now", "L_d15", "L_d30", "L_d60", "L_d120", "L_mean60",
            "T_max24h", "T_min24h", "RH_max24h",
            "T_yday_next2h_max", "RH_yday_next2h_max", "L_yday_next2h_mean",
            "hour_sin", "hour_cos"]
TARGETS = ["y_T_max_next2h", "y_RH_max_next2h"]


def load_serie(path):
    d = pd.read_csv(path, low_memory=False, usecols=["%time", "Tair", "Rhair", "Tot_PAR", "Tot_PAR_Lamps"])
    d = d.apply(pd.to_numeric, errors="coerce")
    # %time = date Excel (jours depuis le 30/12/1899)
    t = pd.to_datetime("1899-12-30") + pd.to_timedelta(d["%time"], unit="D")
    s = pd.DataFrame({"T": d["Tair"].values, "RH": d["Rhair"].values,
                      "L": (d["Tot_PAR"] - d["Tot_PAR_Lamps"].fillna(0)).values},   # lumière solaire seule
                     index=t.dt.round("5min"))
    s = s[~s.index.duplicated()].sort_index()
    s = s.reindex(pd.date_range(s.index.min(), s.index.max(), freq="5min"))
    return s


def clean(s):
    """Valeurs hors plage -> manquantes ; pics isolés retirés (écart à la médiane glissante)."""
    s = s.copy()
    s.loc[(s["T"] < 0) | (s["T"] > 50), "T"] = np.nan
    s.loc[(s["RH"] < 0) | (s["RH"] > 100), "RH"] = np.nan
    s.loc[s["L"] < 0, "L"] = 0.0
    n = 0
    for col, thr in (("T", 3.0), ("RH", 15.0)):
        med = s[col].rolling(7, center=True, min_periods=4).median()
        spike = (s[col] - med).abs() > thr
        n += int(spike.sum()); s.loc[spike, col] = np.nan
    return s, n


def features(s):
    """26 variables, identiques à features.build() du Fog (fenêtre de 289 pas de 5 min)."""
    X = pd.DataFrame(index=s.index)
    for name, col in (("T", "T"), ("RH", "RH"), ("L", "L")):
        a = s[col]
        X[f"{name}_now"] = a
        for k, lab in ((3, "d15"), (6, "d30"), (12, "d60"), (24, "d120")):
            X[f"{name}_{lab}"] = a - a.shift(k)
        X[f"{name}_mean60"] = a.rolling(12, min_periods=10).mean()
    X["T_max24h"] = s["T"].rolling(288, min_periods=260).max()
    X["T_min24h"] = s["T"].rolling(288, min_periods=260).min()
    X["RH_max24h"] = s["RH"].rolling(288, min_periods=260).max()
    # « hier, les 2 heures suivantes » : pas t-287 .. t-264
    X["T_yday_next2h_max"] = s["T"].shift(264).rolling(24, min_periods=20).max()
    X["RH_yday_next2h_max"] = s["RH"].shift(264).rolling(24, min_periods=20).max()
    X["L_yday_next2h_mean"] = s["L"].shift(264).rolling(24, min_periods=20).mean()
    h = s.index.hour + s.index.minute / 60
    X["hour_sin"] = np.sin(2 * np.pi * h / 24); X["hour_cos"] = np.cos(2 * np.pi * h / 24)
    return X[FEATURES]


def targets(s):
    """Maximum sur les 24 pas suivants (t+5 min .. t+2 h), au moins 20 valeurs présentes."""
    fut = lambda a: a[::-1].rolling(24, min_periods=20).max()[::-1].shift(-1)
    return pd.DataFrame({"y_T_max_next2h": fut(s["T"]), "y_RH_max_next2h": fut(s["RH"])}, index=s.index)


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--agc", required=True); ap.add_argument("--out", default="data")
    a = ap.parse_args(); os.makedirs(a.out, exist_ok=True)
    series, parts, log = [], [], []
    for serre in SERRES:
        s, nspk = clean(load_serie(os.path.join(a.agc, serre, "GreenhouseClimate.csv")))
        d = pd.concat([features(s), targets(s)], axis=1).dropna()
        d.insert(0, "compartment", serre); d.index.name = "timestamp"
        parts.append(d)
        ss = s.copy(); ss.insert(0, "compartment", serre); ss.index.name = "timestamp"; series.append(ss)
        log.append(f"{serre:14s} {len(s):6d} pas de 5 min, {nspk:3d} pics retirés, {len(d):6d} lignes complètes")
    pd.concat(series).round(3).to_csv(os.path.join(a.out, "series_clean.csv.gz"))
    D = pd.concat(parts).round(4); D.to_csv(os.path.join(a.out, "dataset.csv.gz"))
    print("\n".join(log)); print(f"TOTAL : {len(D)} lignes, {len(FEATURES)} variables, 2 cibles")


if __name__ == "__main__":
    main()
