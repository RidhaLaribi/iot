"""Compression du modèle pour l'Edge : export en C du modèle LightGBM en deux versions,
même structure, seuls les types changent :
  - float  : seuils float32, valeurs des feuilles float32 ;
  - quantifié : entrées et seuils en int16 (échelle par variable), feuilles en int8 (échelle par modèle).
Produit edge/greenhouse_model_q.h (version quantifiée) et un banc d'essai C (bench/) qui vérifie,
sur PC, que le code C donne les mêmes prévisions que Python (contrôle de cohérence).

  python quantize_export.py --models ../models --data data/dataset.csv.gz --out-h ../../edge/greenhouse_model_q.h"""
import argparse, json, os, subprocess
import numpy as np
import pandas as pd
import lightgbm as lgb
from build_dataset import FEATURES

NF = len(FEATURES)


def cf(v):
    t = f"{v:.9g}"
    return (t if ("." in t or "e" in t or "n" in t) else t + ".0") + "f"


def flatten(booster):
    """Arbres -> tableaux plats ; enfants codés sur 1 octet (bit 7 = feuille)."""
    trees = []
    for t in booster.dump_model()["tree_info"]:
        nodes, leaves = [], []
        def walk(n):
            if "leaf_value" in n:
                leaves.append(n["leaf_value"]); return 0x80 | (len(leaves) - 1)
            i = len(nodes); nodes.append(None)
            assert n["decision_type"] == "<=", n["decision_type"]
            l, r = walk(n["left_child"]), walk(n["right_child"])
            nodes[i] = (n["split_feature"], float(n["threshold"]), l, r); return i
        root = walk(t["tree_structure"])
        trees.append((nodes, leaves, root))
    return trees


def scales(X):
    m = np.abs(X).max(axis=0) * 1.10 + 1e-6
    return 32000.0 / m                     # x_q = round(x * s) tient dans int16 avec 10 % de marge


def predict_tree_ensemble(trees, X, thr_of, leaf_of, xq):
    out = np.zeros(len(X))
    for ti, (nodes, leaves, root) in enumerate(trees):
        for r in range(len(X)):
            c = root
            while not (c & 0x80):
                f, _, l, rr = nodes[c]
                c = l if xq[r, f] <= thr_of(ti, c) else rr
            out[r] += leaf_of(ti, c & 0x7f)
    return out


def c_model(name, trees, s, quant, leaf_scale):
    """Code C d'un modèle (tableaux constants en Flash)."""
    nodes = [n for t in trees for n in t[0]]; leaves = [v for t in trees for v in t[1]]
    noff, loff, o1, o2 = [], [], 0, 0
    for t in trees: noff.append(o1); loff.append(o2); o1 += len(t[0]); o2 += len(t[1])
    roots = [t[2] for t in trees]
    feat = ",".join(str(n[0]) for n in nodes); left = ",".join(str(n[2]) for n in nodes); right = ",".join(str(n[3]) for n in nodes)
    if quant:
        thr = ",".join(str(int(np.floor(n[1] * s[n[0]]))) for n in nodes)
        lv = ",".join(str(int(np.clip(np.round(v * leaf_scale), -127, 127))) for v in leaves)
        tt, lt = "int16_t", "int8_t"
    else:
        thr = ",".join(cf(n[1]) for n in nodes); lv = ",".join(cf(v) for v in leaves); tt, lt = "float", "float"
    P = f"{name}_"
    code = f"""static const uint8_t {P}feat[{len(nodes)}] = {{{feat}}};
static const {tt} {P}thr[{len(nodes)}] = {{{thr}}};
static const uint8_t {P}left[{len(nodes)}] = {{{left}}};
static const uint8_t {P}right[{len(nodes)}] = {{{right}}};
static const {lt} {P}leaf[{len(leaves)}] = {{{lv}}};
static const uint16_t {P}noff[{len(trees)}] = {{{",".join(map(str, noff))}}};
static const uint16_t {P}loff[{len(trees)}] = {{{",".join(map(str, loff))}}};
static const uint8_t {P}root[{len(trees)}] = {{{",".join(map(str, roots))}}};
"""
    xin = "const int16_t *xq" if quant else "const float *x"
    xv = "xq" if quant else "x"
    acc = "int32_t acc = 0;" if quant else "float acc = 0.0f;"
    ret = f"return acc / {cf(leaf_scale)};" if quant else "return acc;"
    code += f"""static float {P}predict({xin}) {{
  {acc}
  for (int t = 0; t < {len(trees)}; t++) {{
    uint8_t c = {P}root[t]; const uint16_t b = {P}noff[t];
    while (!(c & 0x80)) c = ({xv}[{P}feat[b + c]] <= {P}thr[b + c]) ? {P}left[b + c] : {P}right[b + c];
    acc += {P}leaf[{P}loff[t] + (c & 0x7F)];
  }}
  {ret}
}}
"""
    size = len(nodes) * (1 + (2 if quant else 4) + 1 + 1) + len(leaves) * (1 if quant else 4) + len(trees) * 5
    return code, size


def header(models, s, quant, leaf_scales):
    h = ["// Généré par cloud/training/quantize_export.py - ne pas modifier à la main.",
         "// Prévision à 2 h : T max = T actuelle + gh_delta_tmax(x) ; HR max = HR actuelle + gh_delta_rhmax(x).",
         f"// Entrées : les {NF} variables de features.py, dans cet ordre : " + ", ".join(FEATURES),
         "#pragma once", "#include <stdint.h>", "#include <math.h>", f"#define GH_NF {NF}"]
    total = 0
    for name, trees in models.items():
        c, sz = c_model(f"gh_{name}", trees, s, quant, leaf_scales.get(name, 1)); h.append(c); total += sz
    if quant:
        h.append("static const float gh_scale[GH_NF] = {" + ",".join(cf(v) for v in s) + "};")
        h.append("""static void gh_quantize(const float *x, int16_t *xq) {
  for (int i = 0; i < GH_NF; i++) { float v = roundf(x[i] * gh_scale[i]); xq[i] = (int16_t)(v > 32767 ? 32767 : (v < -32767 ? -32767 : v)); }
}
static float gh_delta_tmax(const float *x) { int16_t q[GH_NF]; gh_quantize(x, q); return gh_tmax_predict(q); }
static float gh_delta_rhmax(const float *x) { int16_t q[GH_NF]; gh_quantize(x, q); return gh_rhmax_predict(q); }""")
    else:
        h.append("static float gh_delta_tmax(const float *x) { return gh_tmax_predict(x); }\nstatic float gh_delta_rhmax(const float *x) { return gh_rhmax_predict(x); }")
    return "\n".join(h) + "\n", total


BENCH_C = r"""#include <stdio.h>
#include <stdlib.h>
#include <time.h>
#include MODEL_H
int main(int argc, char **argv) {
  FILE *f = fopen(argv[1], "rb"); int n; fread(&n, 4, 1, f);
  float *X = malloc(sizeof(float) * n * GH_NF); fread(X, sizeof(float), n * GH_NF, f); fclose(f);
  FILE *o = fopen(argv[2], "wb");
  struct timespec a, b; clock_gettime(CLOCK_MONOTONIC, &a);
  for (int i = 0; i < n; i++) { float r[2] = { gh_delta_tmax(X + i * GH_NF), gh_delta_rhmax(X + i * GH_NF) }; fwrite(r, 4, 2, o); }
  clock_gettime(CLOCK_MONOTONIC, &b); fclose(o);
  printf("%.3f\n", ((b.tv_sec - a.tv_sec) * 1e6 + (b.tv_nsec - a.tv_nsec) / 1e3) / n);
  return 0;
}
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", default="../models"); ap.add_argument("--data", required=True)
    ap.add_argument("--out-h", default="../../edge/greenhouse_model_q.h"); ap.add_argument("--bench", default="bench")
    ap.add_argument("--n", type=int, default=5000); ap.add_argument("--out", default="results")
    a = ap.parse_args(); os.makedirs(a.bench, exist_ok=True); os.makedirs(a.out, exist_ok=True)
    d = pd.read_csv(a.data)
    X = d[FEATURES].values.astype(np.float32); s = scales(X)
    boosters = {n: lgb.Booster(model_file=os.path.join(a.models, f"model_{n}.txt")) for n in ("tmax", "rhmax")}
    models = {n: flatten(b) for n, b in boosters.items()}
    leaf_scales = {n: 127.0 / max(abs(v) for t in tr for v in t[1]) for n, tr in models.items()}
    hf, size_f = header(models, s, False, {}); hq, size_q = header(models, s, True, leaf_scales)
    open(os.path.join(a.bench, "model_float.h"), "w").write(hf); open(os.path.join(a.bench, "model_q.h"), "w").write(hq)
    open(a.out_h, "w").write(hq)
    # Échantillon de contrôle (tiré au hasard, graine fixe)
    rng = np.random.default_rng(0); idx = rng.choice(len(d), size=min(a.n, len(d)), replace=False)
    Xs = X[idx]; ref = {n: b.predict(Xs) for n, b in boosters.items()}
    with open(os.path.join(a.bench, "x.bin"), "wb") as f: f.write(np.int32(len(Xs)).tobytes()); f.write(Xs.tobytes())
    open(os.path.join(a.bench, "bench.c"), "w").write(BENCH_C)
    out = {"taille_octets": {"float": size_f, "quantifie": size_q}, "echelles_feuilles": leaf_scales, "n_controle": int(len(Xs))}
    for v in ("float", "q"):
        exe = os.path.join(a.bench, f"bench_{v}")
        subprocess.run(["gcc", "-O2", "-std=gnu99", f'-DMODEL_H="model_{v if v == "q" else "float"}.h"', "-o", exe,
                        os.path.join(a.bench, "bench.c"), "-lm"], check=True)
        us = float(subprocess.run([exe, os.path.join(a.bench, "x.bin"), os.path.join(a.bench, f"y_{v}.bin")],
                                  capture_output=True, text=True, check=True).stdout)
        y = np.fromfile(os.path.join(a.bench, f"y_{v}.bin"), dtype=np.float32).reshape(-1, 2)
        out[v] = {"temps_us_par_prevision_pc": us,
                  "ecart_vs_lightgbm_T": {"moyen": float(np.abs(y[:, 0] - ref["tmax"]).mean()), "max": float(np.abs(y[:, 0] - ref["tmax"]).max())},
                  "ecart_vs_lightgbm_RH": {"moyen": float(np.abs(y[:, 1] - ref["rhmax"]).mean()), "max": float(np.abs(y[:, 1] - ref["rhmax"]).max())}}
        Tn = d["T_now"].values[idx]
        out[v]["decisions_27C_identiques"] = float(((Tn + y[:, 0] >= 27) == (Tn + ref["tmax"] >= 27)).mean())
    json.dump(out, open(os.path.join(a.out, "quantification.json"), "w"), indent=1, ensure_ascii=False)
    print(json.dumps(out, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
