"""
modelo/v3.py - Modelo v3 (dic 2026), sin red y sin Streamlit.

Probado con 6.700 partidos de modussuperseries.com (oct 2025 - dic 2026) y
con las cuotas historicas de Winamax (jun - dic 2026):

  * Nivel de cada jugador = su media de 3 dardos de los partidos anteriores,
    ponderada por legs jugados y con olvido exponencial (vida media H_MEDIA
    dias), acercada a MEDIA_NUEVO con K_MEDIA legs ficticios.
  * Elo de legs (K_ELO): sube o baja segun el % de legs ganados contra lo
    esperado.
  * P(ganar un leg) = logistica(theta0 + theta1 * dif_nivel/5 + theta2 *
    dif_elo/100). En la Modus la ventaja de sacar sale ~0, asi que los legs
    se tratan como independientes: de ahi salen marcadores, ganador,
    handicaps y total de legs.
  * 180s: tasa por leg de cada jugador (olvido H_180) acercada con K_180
    legs a la que corresponde a su nivel, exp(A_180 + B_180*(nivel-85)),
    por los legs esperados -> Poisson.
"""

import csv
import math
import unicodedata
from datetime import datetime

H_MEDIA = 45.0
K_MEDIA = 5.0
MEDIA_NUEVO = 85.0
K_ELO = 32.0
H_180 = 90.0
K_180 = 80.0
A_180 = -1.86
B_180 = 0.054
THETA_POR_DEFECTO = (0.024, 0.25, 0.25)
CABECERA = ["id", "fecha", "hora", "serie", "grupo", "semana", "p1", "l1", "l2", "p2",
            "a1", "a2", "t100_1", "t100_2", "t140_1", "t140_2", "t180_1", "t180_2",
            "coh1", "coa1", "coh2", "coa2", "hc1", "hc2"]


def nombre(s):
    s = unicodedata.normalize("NFD", s or "")
    s = "".join(c for c in s if unicodedata.category(c) != "Mn").lower()
    s = "".join(c for c in s if c.isalpha() or c == " ")
    return " ".join(s.split())


def sg(z):
    return 1.0 / (1.0 + math.exp(-z))


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def es_pareja(serie):
    s = (serie or "").lower()
    return "double" in s or "pairs" in s


def fila_a_partido(r):
    """Fila del CSV -> partido individual terminado, o None."""
    if es_pareja(r.get("serie")):
        return None
    l1, l2, a1, a2 = _f(r.get("l1")), _f(r.get("l2")), _f(r.get("a1")), _f(r.get("a2"))
    if None in (l1, l2, a1, a2) or l1 == l2 or not r.get("fecha"):
        return None
    try:
        t = datetime.fromisoformat(f"{r['fecha']}T{r.get('hora') or '00:00'}")
    except ValueError:
        return None
    return {"id": int(r["id"]), "t": t, "serie": r.get("serie", ""), "p1": r["p1"], "p2": r["p2"],
            "l1": int(l1), "l2": int(l2), "a1": a1, "a2": a2,
            "t180_1": _f(r.get("t180_1")) or 0.0, "t180_2": _f(r.get("t180_2")) or 0.0}


def cargar_partidos(ruta):
    """Partidos individuales con resultado del CSV, ordenados por fecha."""
    out = []
    with open(ruta, encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            m = fila_a_partido(r)
            if m:
                out.append(m)
    out.sort(key=lambda m: (m["t"], m["id"]))
    return out


class Estado:
    """Estado de todos los jugadores; se actualiza partido a partido."""

    def __init__(self, media_180=0.172):
        self.j = {}
        self.media_180 = media_180

    def _get(self, n):
        return self.j.setdefault(n, {"t": None, "W": 0.0, "SA": 0.0, "L": 0.0, "S180": 0.0,
                                     "elo": 1500.0, "n": 0})

    @staticmethod
    def _olvidar(s, t):
        if s["t"] is not None:
            dias = (t - s["t"]).total_seconds() / 86400.0
            if dias > 0:
                f = 0.5 ** (dias / H_MEDIA)
                f180 = 0.5 ** (dias / H_180)
                s["W"] *= f
                s["SA"] *= f
                s["L"] *= f180
                s["S180"] *= f180
        if s["t"] is None or t > s["t"]:
            s["t"] = t

    def rasgos(self, p1, p2, t):
        """Rasgos de un partido ANTES de jugarse. No cambia el estado."""
        a = dict(self.j.get(nombre(p1)) or self._nuevo())
        b = dict(self.j.get(nombre(p2)) or self._nuevo())
        self._olvidar(a, t)
        self._olvidar(b, t)

        def nivel(s):
            return (s["SA"] + K_MEDIA * MEDIA_NUEVO) / (s["W"] + K_MEDIA)

        def tasa(s):
            previa = math.exp(A_180 + B_180 * (nivel(s) - 85.0))
            return (s["S180"] + K_180 * previa) / (s["L"] + K_180)

        return {"d": nivel(a) - nivel(b), "delo": (a["elo"] - b["elo"]) / 100.0,
                "nivel1": nivel(a), "nivel2": nivel(b), "r180_1": tasa(a), "r180_2": tasa(b),
                "n1": a["n"], "n2": b["n"]}

    @staticmethod
    def _nuevo():
        return {"t": None, "W": 0.0, "SA": 0.0, "L": 0.0, "S180": 0.0, "elo": 1500.0, "n": 0}

    def actualizar(self, m):
        a, b = self._get(nombre(m["p1"])), self._get(nombre(m["p2"]))
        self._olvidar(a, m["t"])
        self._olvidar(b, m["t"])
        legs = m["l1"] + m["l2"]
        a["W"] += legs
        a["SA"] += legs * m["a1"]
        b["W"] += legs
        b["SA"] += legs * m["a2"]
        a["L"] += legs
        a["S180"] += m["t180_1"]
        b["L"] += legs
        b["S180"] += m["t180_2"]
        e = 1.0 / (1.0 + 10 ** (-(a["elo"] - b["elo"]) / 400.0))
        s = m["l1"] / legs
        a["elo"] += K_ELO * (s - e)
        b["elo"] -= K_ELO * (s - e)
        a["n"] += 1
        b["n"] += 1


def marcadores(p, T=4):
    """{(legs1, legs2): prob} con legs independientes, P(J1 gana un leg) = p."""
    out = {}
    for k in range(T):
        c = math.comb(T - 1 + k, k)
        out[(T, k)] = c * p ** T * (1 - p) ** k
        out[(k, T)] = c * (1 - p) ** T * p ** k
    return out


def p_leg(theta, r):
    return sg(theta[0] + theta[1] * r["d"] / 5.0 + theta[2] * r["delo"])


def _pois(lam, k):
    return math.exp(-lam) * lam ** k / math.factorial(k)


def probabilidades(theta, r, T=4):
    """Probabilidades de un partido: dist de marcadores, p1, 1X2 de 180s."""
    pl = p_leg(theta, r)
    dist = marcadores(pl, T)
    legs_esp = sum((a + b) * v for (a, b), v in dist.items())
    lam1, lam2 = r["r180_1"] * legs_esp, r["r180_2"] * legs_esp
    m1 = m2 = emp = 0.0
    for i in range(16):
        for j in range(16):
            q = _pois(lam1, i) * _pois(lam2, j)
            if i > j:
                m1 += q
            elif j > i:
                m2 += q
            else:
                emp += q
    return {"p_leg": pl, "dist": dist, "p1": sum(v for (a, b), v in dist.items() if a > b),
            "legs_esp": legs_esp, "lam1": lam1, "lam2": lam2, "mas180": (m1, emp, m2),
            "rasgos": r}


def ajustar_theta(filas):
    """theta por maxima verosimilitud de los marcadores. Con legs
    independientes es una regresion logistica con l1 exitos y l2 fracasos.
    filas: [(rasgos, l1, l2)]."""
    import numpy as np
    if len(filas) < 50:
        return list(THETA_POR_DEFECTO)
    X = np.array([[1.0, r["d"] / 5.0, r["delo"]] for r, _, _ in filas])
    s = np.array([l1 for _, l1, _ in filas], dtype=float)
    f = np.array([l2 for _, _, l2 in filas], dtype=float)
    b = np.array(THETA_POR_DEFECTO, dtype=float)
    for _ in range(50):
        p = 1 / (1 + np.exp(-X @ b))
        n = s + f
        g = X.T @ (s - n * p)
        H = (X * (n * p * (1 - p))[:, None]).T @ X
        d = np.linalg.solve(H, g)
        b = b + d
        if np.abs(d).max() < 1e-10:
            break
    return [float(v) for v in b]


def prob_seleccion(P, sel):
    """Probabilidad del modelo v3 para una seleccion del boton/OddsPapi
    (mismo formato que modelo.motor.probabilidad). None si no aplica."""
    dist = P["dist"]
    t = sel.get("tipo")
    if t == "ganador":
        p1 = sum(v for (a, b), v in dist.items() if a > b)
        return p1 if sel["jugador"] == 1 else 1 - p1
    if t == "handicap":
        h = float(sel["linea"])
        if sel["jugador"] == 1:
            return sum(v for (a, b), v in dist.items() if a + h > b)
        return sum(v for (a, b), v in dist.items() if b + h > a)
    if t == "total_legs":
        L = float(sel["linea"])
        ov = sum(v for (a, b), v in dist.items() if a + b > L)
        return ov if sel["lado"] == "mas" else 1 - ov
    if t == "mas_180":
        m1, emp, m2 = P["mas180"]
        return {1: m1, 0: emp, 2: m2}[sel["quien"]]
    if t == "hcap_180":
        m1, emp, m2 = P["mas180"]
        pj = m1 if sel["jugador"] == 1 else m2
        if float(sel["linea"]) == 0.5:
            return pj + emp
        if float(sel["linea"]) == -0.5:
            return pj
    return None


# ─────────────────────────────────────────────────────────────────────────────
# Uso desde la app y el vigia
# ─────────────────────────────────────────────────────────────────────────────

MIN_PARTIDOS = 1        # con menos partidos de algun jugador se usa el modelo viejo
MARCADORES_BO7 = [(4, 0), (4, 1), (4, 2), (4, 3), (3, 4), (2, 4), (1, 4), (0, 4)]
_MOTOR = None


def usar_motor(m):
    """Registra el motor v3 (vigia.v3.MotorV3) que usaran calcular_partido y la app."""
    global _MOTOR
    _MOTOR = m


def motor():
    return _MOTOR


def hora_uk(dt=None):
    """Hora de la web de la Modus (Reino Unido, sin zona) para un datetime
    (con zona; sin zona se toma como hora de Madrid)."""
    from zoneinfo import ZoneInfo
    if dt is None:
        dt = datetime.now(ZoneInfo("Europe/Madrid"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ZoneInfo("Europe/Madrid"))
    return dt.astimezone(ZoneInfo("Europe/London")).replace(tzinfo=None)


def calc(P):
    """Probabilidades v3 con el formato de modelo.motor.calcular_partido."""
    return {"p1": P["p1"], "p2": 1.0 - P["p1"],
            "dist": {m: P["dist"].get(m, 0.0) for m in MARCADORES_BO7},
            "lam1": P["lam1"], "lam2": P["lam2"], "mas_180": tuple(P["mas180"]), "v3": True}


def calc_por_jugadores(j1, j2, ahora=None):
    """calc v3 para dos jugadores de la app ({'nombre_original': ...}) si
    hay motor y los dos tienen historial; si no, None."""
    m = _MOTOR
    if m is None:
        return None
    n1 = (j1 or {}).get("nombre_original") or (j1 or {}).get("nombre")
    n2 = (j2 or {}).get("nombre_original") or (j2 or {}).get("nombre")
    if not n1 or not n2:
        return None
    try:
        P = m.probabilidades(n1, n2, ahora)
    except Exception:
        return None
    if min(P["rasgos"]["n1"], P["rasgos"]["n2"]) < MIN_PARTIDOS:
        return None
    return calc(P)


def mercados_app(P):
    """Lo que pinta Value Bets, con el mismo formato que las funciones de
    modelo.motor: (v1, v2), prob_180s, quien_hace_mas_180s,
    handicaps_legs, legs_totales y marcadores."""
    d = {m: P["dist"].get(m, 0.0) for m in MARCADORES_BO7}
    l1, l2 = P["lam1"], P["lam2"]

    def mas(lam, k):
        return 1.0 - sum(_pois(lam, i) for i in range(k + 1))

    m180 = {"J1 +0.5": mas(l1, 0), "J1 +1.5": mas(l1, 1), "J2 +0.5": mas(l2, 0),
            "J2 +1.5": mas(l2, 1), "Ambos +0.5": mas(l1, 0) * mas(l2, 0),
            "Total +1.5": mas(l1 + l2, 1), "Total +2.5": mas(l1 + l2, 2)}
    a = d[(4, 0)] + d[(4, 1)]
    b = d[(0, 4)] + d[(1, 4)]
    hc = {"J1 -1.5 Legs": a + d[(4, 2)], "J1 -2.5 Legs": a,
          "J1 +1.5 Legs": 1 - (b + d[(2, 4)]), "J1 +2.5 Legs": 1 - b,
          "J2 -1.5 Legs": b + d[(2, 4)], "J2 -2.5 Legs": b,
          "J2 +1.5 Legs": 1 - (a + d[(4, 2)]), "J2 +2.5 Legs": 1 - a}
    over = d[(4, 2)] + d[(2, 4)] + d[(4, 3)] + d[(3, 4)]
    legs = {"Más de 5.5": over, "Menos de 5.5": 1 - over}
    return (P["p1"], 1 - P["p1"]), m180, tuple(P["mas180"]), hc, legs, d


def probabilidades_fuera_de_muestra(partidos, consultas, T=4):
    """Probabilidades de partidos pasados usando SOLO los partidos jugados
    antes de cada uno (para simular reglas sin hacer trampa).
    partidos: cargar_partidos / fila_a_partido ordenados. consultas:
    [(t_uk, j1, j2, clave)]. Devuelve {clave: probabilidades}."""
    consultas = sorted(consultas, key=lambda c: c[0])
    est, entreno = Estado(), []
    theta, mes = list(THETA_POR_DEFECTO), None
    out, i = {}, 0
    for m in list(partidos) + [None]:
        tm = m["t"] if m else datetime.max
        while i < len(consultas) and consultas[i][0] <= tm:
            t, j1, j2, clave = consultas[i]
            if (t.year, t.month) != mes:
                mes = (t.year, t.month)
                theta = ajustar_theta(entreno[-4000:])
            r = est.rasgos(j1, j2, t)
            out[clave] = probabilidades(theta, r, T)
            i += 1
        if m is None:
            break
        entreno.append((est.rasgos(m["p1"], m["p2"], m["t"]), m["l1"], m["l2"]))
        est.actualizar(m)
    return out
