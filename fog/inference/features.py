"""Construction des 26 features à partir de l'historique 5 min (T, HR, lumière PAR).
Reproduit exactement gh_features() de greenhouse_model.h (version C de l'Edge)."""
import math
from collections import deque

N = 289  # lectures conservées : t-288 .. t
NAN = float("nan")

FEATURES = ["T_now", "T_d15", "T_d30", "T_d60", "T_d120", "T_mean60",
            "RH_now", "RH_d15", "RH_d30", "RH_d60", "RH_d120", "RH_mean60",
            "L_now", "L_d15", "L_d30", "L_d60", "L_d120", "L_mean60",
            "T_max24h", "T_min24h", "RH_max24h",
            "T_yday_next2h_max", "RH_yday_next2h_max", "L_yday_next2h_mean",
            "hour_sin", "hour_cos"]


class History:
    def __init__(self):
        self.T, self.RH, self.L = (deque([NAN] * N, maxlen=N) for _ in range(3))
        self.count = 0

    def push(self, t, rh, par):
        self.T.append(t if 0 <= t <= 50 else NAN)
        self.RH.append(rh if 0 <= rh <= 100 else NAN)
        self.L.append(par if par >= 0 else NAN)
        self.count = min(self.count + 1, N)


def _ago(a, k):
    return a[N - 1 - k]


def _stat(a, k_from, k_to, min_n, mode):
    vals = [v for v in (_ago(a, k) for k in range(k_from, k_to + 1)) if not math.isnan(v)]
    if len(vals) < min_n:
        return NAN
    return sum(vals) / len(vals) if mode == "mean" else (max(vals) if mode == "max" else min(vals))


def build(h, hour):
    """Retourne la liste de 26 valeurs, ou None si une valeur manque."""
    x = []
    for a in (h.T, h.RH, h.L):
        now = _ago(a, 0)
        x += [now, now - _ago(a, 3), now - _ago(a, 6), now - _ago(a, 12), now - _ago(a, 24), _stat(a, 0, 11, 10, "mean")]
    x += [_stat(h.T, 0, 287, 260, "max"), _stat(h.T, 0, 287, 260, "min"), _stat(h.RH, 0, 287, 260, "max"),
          _stat(h.T, 264, 287, 20, "max"), _stat(h.RH, 264, 287, 20, "max"), _stat(h.L, 264, 287, 20, "mean"),
          math.sin(2 * math.pi * hour / 24), math.cos(2 * math.pi * hour / 24)]
    return None if any(math.isnan(v) for v in x) else x


def hours_above(h, thr=90.0, steps=288):
    """Heures cumulées (sur 24 h) avec HR >= thr : indicateur de risque maladie."""
    n = sum(1 for k in range(steps) if not math.isnan(_ago(h.RH, k)) and _ago(h.RH, k) >= thr)
    return n * 5 / 60.0
