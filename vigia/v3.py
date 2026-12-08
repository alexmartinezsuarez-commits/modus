"""
vigia/v3.py - Modelo v3 y reglas de aviso de diciembre de 2026.

Historial: datos_v3/modus_partidos.csv (estadisticas de cada partido de
modussuperseries.com). En cada pasada del vigia se anaden los partidos nuevos
de la web (pocas paginas cada vez) y GitHub guarda la carpeta en su cache
entre pasadas (ver .github/workflows/vigia.yml).

Reglas (probadas con las cuotas historicas de Winamax, jun - dic 2026; edge =
p * cuota - 1). Cada partido avisa una vez con todas las que cumple:

  FAVORITO   ganador, cuota <= 1,40 y edge del modelo >= -5 %. Todas las
             semanas. 5 EUR. Es la unica confirmada fuera de muestra
             (+8 % en 256 apuestas de semanas normales; +7 % en especiales).
  DOBLE      si hay otro FAVORITO de hoy que aun no ha empezado, se propone
             la combinada de los dos. 2,5 EUR. (+18 % en 108 dobles)
  En prueba (solo semanas normales de la Series, 2,5 EUR; positivas pero
  con pocas apuestas o pocos meses):
  NO_FAV     ganador, cuota >= 1,70 y edge >= 10 % con la mezcla 50/50 del
             modelo y la cuota justa de Winamax.
  MAS180     mas 180s (un jugador, no el empate), cuota 2,50-3,50 y edge del
             modelo entre 0 y 10 %.
  HCAP       handicap -1,5 de un jugador, cuota >= 1,70 y edge >= -5 %.
"""

import csv
import html as htmllib
import logging
import math
import os
import re
import time
import urllib.request
from urllib.parse import quote
from datetime import datetime, timedelta
from pathlib import Path

from modelo import v3 as mv

log = logging.getLogger(__name__)

CARPETA = Path(os.environ.get("V3_DATOS", Path(__file__).resolve().parent.parent / "datos_v3"))
URL_PARTIDO = "https://modussuperseries.com/match-db-stats.php?match_id={}"
URL_RESULTADOS = "https://modussuperseries.com/results"
PAUSA_WEB = 0.3            # segundos entre paginas
PAGINAS_POR_VUELTA = 25    # como mucho, en cada puesta al dia
PUESTA_AL_DIA_SEG = 240    # cada cuanto se miran partidos nuevos
SERIE_CADA_SEG = 3600
IDS_CADA_SEG = 900          # cada cuanto se releen los ids de la semana

# Reglas
FAV_CUOTA_MAX = 1.40
FAV_EDGE_MIN = -0.05
FAV_IMPORTE = 5.0
DOBLE_IMPORTE = 2.5
PRUEBA_IMPORTE = 2.5
NOFAV_CUOTA_MIN = 1.70
NOFAV_EDGE_MIN = 0.10
NOFAV_PESO_MODELO = 0.5
M180_CUOTA = (2.50, 3.50)
M180_EDGE = (0.0, 0.10)
HCAP_LINEA = -1.5
HCAP_CUOTA_MIN = 1.70
HCAP_EDGE_MIN = -0.05

ETIQUETAS = {"FAVORITO": "favorito", "NO_FAV": "🧪 no favorito", "MAS180": "🧪 180s",
             "HCAP": "🧪 hándicap"}


# ─────────────────────────────────────────────────────────────────────────────
# Web de la Modus
# ─────────────────────────────────────────────────────────────────────────────

def _bajar(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (vigia-modus)"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def _limpio(s):
    s = re.sub(r"<[^>]+>", "", s or "")
    return " ".join(htmllib.unescape(s).split())


def leer_partido(texto, id_):
    """Dict con las stats de la pagina de un partido, o None si no hay partido."""
    m = re.search(r'class="meta-right">(.*?)</div>', texto, re.S)
    tabs = [_limpio(t) for t in re.findall(r"<a[^>]*>(.*?)</a>", m.group(1), re.S)] if m else []
    m2 = re.search(r'class="mobile-tabs">(.*?)</div>', texto, re.S)
    tabs2 = [_limpio(t) for t in re.findall(r"<a[^>]*>(.*?)</a>", m2.group(1), re.S)] if m2 else []
    p1 = re.search(r'player-one[^"]*">(.*?)</div>', texto, re.S)
    p2 = re.search(r'player-two[^"]*">(.*?)</div>', texto, re.S)
    sc = re.search(r'class="score-area">\s*<span[^>]*>(\d+)</span>\s*<span[^>]*>(\d+)</span>', texto, re.S)
    if not (p1 and p2 and sc):
        return None
    stats = {}
    for izq, etiqueta, der in re.findall(
            r'<div class="stat-left[^"]*">(.*?)</div>\s*<div class="stat-label[^"]*">(.*?)</div>\s*'
            r'<div class="stat-right[^"]*">(.*?)</div>', texto, re.S):
        stats[_limpio(etiqueta).lower()] = (_limpio(izq).replace("%", ""), _limpio(der).replace("%", ""))
    fecha = hora = ""
    if tabs:
        mf = re.match(r"(\d+ \w+ \d{4}) / (\d+:\d+)", tabs[0])
        if mf:
            fecha = datetime.strptime(mf.group(1), "%d %b %Y").date().isoformat()
            hora = mf.group(2)

    def par(k):
        return stats.get(k, ("", ""))

    def co(v):
        mm = re.match(r"(\d+)/(\d+)", v or "")
        return (mm.group(1), mm.group(2)) if mm else ("", "")

    c1, c2 = par("checkouts")
    return {
        "id": id_, "fecha": fecha, "hora": hora,
        "serie": tabs[1] if len(tabs) > 1 else "", "grupo": tabs[2] if len(tabs) > 2 else "",
        "semana": next((t for t in tabs2 if t.lower().startswith("week")), ""),
        "p1": _limpio(p1.group(1)), "l1": sc.group(1), "l2": sc.group(2), "p2": _limpio(p2.group(1)),
        "a1": par("average")[0], "a2": par("average")[1],
        "t100_1": par("100+")[0], "t100_2": par("100+")[1],
        "t140_1": par("140+")[0], "t140_2": par("140+")[1],
        "t180_1": par("180s")[0], "t180_2": par("180s")[1],
        "coh1": co(c1)[0], "coa1": co(c1)[1], "coh2": co(c2)[0], "coa2": co(c2)[1],
        "hc1": par("high checkout")[0], "hc2": par("high checkout")[1],
    }


def terminado(fila, ahora):
    """Un partido esta terminado si alguien llego a 4 legs, o a 3 y ya hace
    mas de 40 min de su hora (algunos formatos son al mejor de 5)."""
    try:
        l1, l2 = int(fila["l1"]), int(fila["l2"])
    except (TypeError, ValueError):
        return False
    if max(l1, l2) >= 4:
        return True
    if max(l1, l2) == 3 and fila.get("fecha"):
        try:
            t = datetime.fromisoformat(f"{fila['fecha']}T{fila.get('hora') or '00:00'}")
        except ValueError:
            return False
        return ahora.replace(tzinfo=None) - t > timedelta(minutes=40)
    return False


def serie_de_la_web(texto):
    """Nombre de la serie que la web muestra por defecto (la actual)."""
    m = re.search(r'id="seriesSelect"(.*?)</select>', texto, re.S)
    if not m:
        return ""
    sel = re.search(r'<option[^>]*selected[^>]*>(.*?)</option>', m.group(1), re.S)
    if sel:
        return _limpio(sel.group(1))
    ops = re.findall(r"<option[^>]*>(.*?)</option>", m.group(1), re.S)
    return _limpio(ops[-1]) if ops else ""


def es_regular(serie):
    return bool(re.match(r"series\s*\d+", (serie or "").strip().lower()))


# ─────────────────────────────────────────────────────────────────────────────
# Historial y modelo
# ─────────────────────────────────────────────────────────────────────────────

class MotorV3:
    """Historial de partidos + estado del modelo v3. bajar: funcion url ->
    html (se inyecta en las pruebas)."""

    def __init__(self, carpeta=CARPETA, bajar=_bajar, pausa=PAUSA_WEB):
        self.carpeta = Path(carpeta)
        self.csv = self.carpeta / "modus_partidos.csv"
        self.bajar = bajar
        self.pausa = pausa
        self.filas = {}          # id -> fila del CSV
        self.estado = None
        self.theta = list(mv.THETA_POR_DEFECTO)
        self._ultimo = 0         # ultimo id con partido terminado
        self._pendientes = set() # ids vistos sin terminar
        self._t_dia = 0.0
        self._serie, self._t_serie = "", 0.0
        self._ids_web, self._t_ids = set(), 0.0
        self.cargar()

    @classmethod
    def crear(cls, carpeta=CARPETA):
        """MotorV3 si existe el historial; si no, None (el vigia usa las reglas viejas)."""
        if not (Path(carpeta) / "modus_partidos.csv").exists():
            log.warning("Sin %s: el vigia usa las reglas antiguas", Path(carpeta) / "modus_partidos.csv")
            return None
        return cls(carpeta)

    def cargar(self):
        if self.csv.exists():
            with open(self.csv, encoding="utf-8") as fh:
                for r in csv.DictReader(fh):
                    try:
                        self.filas[int(r["id"])] = r
                    except (KeyError, ValueError):
                        continue
        hechos = [i for i, r in self.filas.items() if mv.fila_a_partido(r)]
        self._ultimo = max(hechos) if hechos else 0
        self._reconstruir()

    def _reconstruir(self):
        partidos = sorted((m for m in (mv.fila_a_partido(r) for r in self.filas.values()) if m),
                          key=lambda m: (m["t"], m["id"]))
        est = mv.Estado()
        entreno = []
        for m in partidos:
            r = est.rasgos(m["p1"], m["p2"], m["t"])
            entreno.append((r, m["l1"], m["l2"]))
            est.actualizar(m)
        self.estado = est
        self.theta = mv.ajustar_theta(entreno[-4000:])
        self.n_partidos = len(partidos)

    def _guardar(self):
        self.carpeta.mkdir(parents=True, exist_ok=True)
        tmp = self.csv.with_suffix(".tmp")
        with open(tmp, "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=mv.CABECERA, extrasaction="ignore")
            w.writeheader()
            for i in sorted(self.filas):
                w.writerow(self.filas[i])
        os.replace(tmp, self.csv)

    def ids_de_la_web(self):
        """ids de los partidos de la semana actual y de la anterior, sacados
        de las paginas de resultados de cada grupo (la web tiene huecos en la
        numeracion, asi que no basta con ir sumando 1). Tambien apunta la
        serie actual."""
        html = self.bajar(URL_RESULTADOS)
        self._serie, self._t_serie = serie_de_la_web(html) or self._serie, time.time()
        ids = {int(x) for x in re.findall(r"match_id=(\d+)", html)}
        bloque_s = re.search(r'id="seriesSelect"(.*?)</select>', html, re.S)
        bloque_w = re.search(r'id="weekSelect"(.*?)</select>', html, re.S)
        sid = re.search(r'<option value="(\d+)"[^>]*selected', bloque_s.group(1)) if bloque_s else None
        semanas = re.findall(r'<option value="(\d+)"([^>]*)>', bloque_w.group(1)) if bloque_w else []
        if not sid or not semanas:
            return ids
        orden = [w for w, _ in semanas]
        actual = next((w for w, attrs in semanas if "selected" in attrs), orden[-1])
        i = orden.index(actual)
        elegidas = [actual] + ([orden[i - 1]] if i > 0 else [])
        grupos = re.findall(r"changeGroup\('([^']+)'\)", html) or ["Group A", "Group B", "Group C", "Final"]
        for w in elegidas:
            for g in dict.fromkeys(grupos):
                if w == actual and g == "Group A":
                    continue
                url = f"{URL_RESULTADOS}?series_id={sid.group(1)}&week_id={w}&group={quote(g)}"
                try:
                    ids |= {int(x) for x in re.findall(r"match_id=(\d+)", self.bajar(url))}
                except Exception as e:
                    log.warning("v3: no se pudo leer %s: %s", url, e)
                if self.pausa:
                    time.sleep(self.pausa)
        return ids

    def ponerse_al_dia(self, ahora, forzar=False, max_paginas=PAGINAS_POR_VUELTA):
        """Baja de la web los partidos terminados que faltan en el historial
        (como mucho max_paginas paginas). Devuelve cuantos nuevos hay."""
        if not forzar and time.time() - self._t_dia < PUESTA_AL_DIA_SEG:
            return 0
        self._t_dia = time.time()
        if forzar or time.time() - self._t_ids > IDS_CADA_SEG:
            try:
                self._ids_web = self.ids_de_la_web()
                self._t_ids = time.time()
            except Exception as e:
                log.warning("v3: no se pudo leer la pagina de resultados: %s", e)
        hechos = set(self.filas)
        candidatos = sorted((self._ids_web - hechos) | self._pendientes
                            | set(range(self._ultimo + 1, self._ultimo + 4)))
        nuevos, sin_jugar = 0, 0
        for id_ in candidatos[:max_paginas]:
            try:
                fila = leer_partido(self.bajar(URL_PARTIDO.format(id_)), id_)
            except Exception as e:
                log.warning("modussuperseries.com no responde (%s): sigo con lo que hay", e)
                break
            if self.pausa:
                time.sleep(self.pausa)
            if fila is None:
                continue
            if terminado(fila, ahora):
                self.filas[id_] = fila
                self._pendientes.discard(id_)
                self._ultimo = max(self._ultimo, id_)
                nuevos += 1
                sin_jugar = 0
            else:
                self._pendientes.add(id_)
                sin_jugar += 1
                if sin_jugar >= 3:      # los siguientes aun no se han jugado
                    break
        if nuevos:
            self._guardar()
            self._reconstruir()
            log.info("v3: %d partidos nuevos (historial: %d)", nuevos, self.n_partidos)
        return nuevos

    def serie_actual(self):
        if time.time() - self._t_serie > SERIE_CADA_SEG or not self._serie:
            try:
                self._serie = serie_de_la_web(self.bajar(URL_RESULTADOS)) or self._serie
            except Exception as e:
                log.warning("No se pudo leer la serie actual: %s", e)
            self._t_serie = time.time()
        return self._serie

    def probabilidades(self, j1, j2, ahora=None, T=4):
        r = self.estado.rasgos(j1, j2, mv.hora_uk(ahora))
        return mv.probabilidades(self.theta, r, T=T)

    def partidos_ordenados(self):
        return sorted((m for m in (mv.fila_a_partido(r) for r in self.filas.values()) if m),
                      key=lambda m: (m["t"], m["id"]))

    def series_por_dia(self):
        """{fecha: serie} segun el historial (la de mas partidos ese dia)."""
        cuenta = {}
        for r in self.filas.values():
            c = cuenta.setdefault(r.get("fecha"), {})
            c[r.get("serie", "")] = c.get(r.get("serie", ""), 0) + 1
        return {f: max(c, key=c.get) for f, c in cuenta.items() if f}


_COMPARTIDO = {"motor": None, "t": 0.0}
APP_TIMEOUT_SEG = 6            # la app no espera mas por pagina
APP_PUESTA_AL_DIA_SEG = 600    # la app mira partidos nuevos cada 10 min


def motor_compartido(ponerse_al_dia=True, max_paginas=8):
    """Un MotorV3 para toda la app (se crea la primera vez) registrado en
    modelo.v3 para que calcular_partido use el modelo v3. Cada pocos minutos
    baja como mucho max_paginas partidos nuevos. None si no hay historial."""
    m = _COMPARTIDO["motor"]
    if m is None:
        try:
            m = MotorV3.crear()
        except Exception:
            log.exception("No se pudo cargar el modelo v3")
            m = None
        if m is None:
            return None
        m.pausa = 0.05
        # en la app, sin esperas largas si la web tarda en contestar
        m.bajar = lambda url: _bajar(url, timeout=APP_TIMEOUT_SEG)
        _COMPARTIDO["motor"] = m
        mv.usar_motor(m)
    # en la app basta con mirar partidos nuevos cada APP_PUESTA_AL_DIA_SEG
    if ponerse_al_dia and time.time() - _COMPARTIDO["t"] >= APP_PUESTA_AL_DIA_SEG:
        _COMPARTIDO["t"] = time.time()
        try:
            m.ponerse_al_dia(datetime.now(), max_paginas=max_paginas)
        except Exception:
            log.exception("v3: no se pudo poner al dia")
    return m


# ─────────────────────────────────────────────────────────────────────────────
# "Si las hubieras hecho todas" con las reglas nuevas
# ─────────────────────────────────────────────────────────────────────────────

def _hora_consulta(f):
    """Hora (Reino Unido, sin zona) justo antes del partido de una fila de
    cuotas_winamax: su 'inicio' o, si no, la hora de la lectura."""
    texto = str(f.get("inicio") or "").strip()
    try:
        t = datetime.fromisoformat(texto) if texto else datetime.fromisoformat(
            f"{f.get('fecha')}T{(str(f.get('hora') or '00:00'))[:5]}")
    except ValueError:
        return None
    return mv.hora_uk(t) - timedelta(minutes=10)


def simulacion_todas_v3(filas_winamax, motor):
    """'Si las hubieras hecho todas' con las reglas de vigia/v3.py y el
    modelo v3 calculado SOLO con los partidos anteriores a cada uno.
    De cada partido cuenta la ultima lectura con alguna apuesta; todas sus
    apuestas (FAVORITO 5 EUR, las de prueba 2,5 EUR; la doble no).
    Devuelve (apuestas con la forma de 'alertas', detalle por partido)."""
    import json
    from vigia.registro import AVISO_APUESTA, num
    partidos = {}
    for f in filas_winamax or []:
        if not f.get("seleccion_json"):
            continue
        clave = (f.get("fecha"), f.get("match_id") or f"{f.get('j1')}|{f.get('j2')}")
        partidos.setdefault(clave, []).append(f)
    consultas = []
    for clave, fs in partidos.items():
        t = _hora_consulta(fs[0])
        if t is not None:
            consultas.append((t, fs[0].get("j1", ""), fs[0].get("j2", ""), clave))
    P_de = mv.probabilidades_fuera_de_muestra(motor.partidos_ordenados(), consultas)
    series = motor.series_por_dia()
    mejores, detalle = [], []
    for clave, fs in partidos.items():
        fecha = clave[0]
        nombre = f"{fs[0].get('j1')} vs {fs[0].get('j2')}"
        d = {"fecha": fecha, "partido": nombre, "cuenta": False, "motivo": "", "apuesta": None}
        detalle.append(d)
        P = P_de.get(clave)
        if P is None:
            d["motivo"] = "sin hora del partido"
            continue
        if min(P["rasgos"]["n1"], P["rasgos"]["n2"]) < mv.MIN_PARTIDOS:
            d["motivo"] = "algún jugador sin partidos en el historial"
            continue
        regular = es_regular(series.get(fecha, ""))
        lecturas = {}
        for f in fs:
            lecturas.setdefault(num(f.get("lectura")), []).append(f)
        elegidas = []
        for lect in sorted(lecturas, reverse=True):
            filas = lecturas[lect]
            sels, por_json = [], {}
            for f in filas:
                try:
                    sel = json.loads(f["seleccion_json"])
                except ValueError:
                    continue
                c = num(f.get("cuota"))
                if c and c > 1:
                    sels.append({"sel": sel, "cuota": c})
                    por_json[json.dumps(sel, sort_keys=True)] = f
            ap = apuestas(P, sels, regular, lambda sel: "")
            if ap:
                for a in ap:
                    f = por_json.get(json.dumps(a["sel"], sort_keys=True))
                    if f is None:
                        continue
                    elegidas.append(dict(
                        f, tipo_aviso=AVISO_APUESTA, estado="", partido=nombre,
                        seleccion=f"{f.get('seleccion')} ({ETIQUETAS[a['regla']]})",
                        mercado=f.get("mercado"), regla=a["regla"], p_modelo=round(a["p"], 4),
                        edge=round(a["ev"]["edge"], 4), importe=a["ev"]["importe"]))
                break
        if not elegidas:
            d["motivo"] = ("ninguna regla" + ("" if regular else " (semana especial: solo cuenta "
                                                                "la de favoritos)"))
            continue
        principal = dict(elegidas[0])
        if len(elegidas) > 1:
            principal["seleccion"] += f" + {len(elegidas) - 1} más"
        d.update(cuenta=True, apuesta=principal)
        mejores.extend(elegidas)
    orden = lambda f: (str(f.get("fecha")), str(f.get("hora")))  # noqa: E731
    detalle.sort(key=lambda d: (str(d["fecha"]), d["partido"]))
    return sorted(mejores, key=orden), detalle


# ─────────────────────────────────────────────────────────────────────────────
# Reglas
# ─────────────────────────────────────────────────────────────────────────────

def _logit(p):
    p = min(0.995, max(0.005, p))
    return math.log(p / (1 - p))


def _justa_ganador(selecciones, jugador):
    """Probabilidad justa de Winamax (sin margen) de que gane `jugador`."""
    c = {s["sel"]["jugador"]: s["cuota"] for s in selecciones if s["sel"].get("tipo") == "ganador"}
    if 1 not in c or 2 not in c:
        return None
    inv = {k: 1 / v for k, v in c.items()}
    return inv[jugador] / (inv[1] + inv[2])


def _ev(p, cuota, edge_exigido, importe):
    return {"edge": p * cuota - 1, "edge_exigido": edge_exigido, "verde": False,
            "importe": importe, "margen": p - 1 / cuota}


def apuestas(P, selecciones, regular, texto):
    """Apuestas que cumplen alguna regla. P: mv.probabilidades del partido
    (J1 = primero del cartel). selecciones: las de vigia.boton.preparar.
    texto: funcion sel -> texto corto. Devuelve [{texto, cuota, p, ev, regla}]
    ordenadas: primero FAVORITO, luego las de prueba."""
    out = []
    for s in selecciones:
        sel, c = s["sel"], s["cuota"]
        p = mv.prob_seleccion(P, sel)
        if p is None or not c or c <= 1.0:
            continue
        e = p * c - 1
        t = sel.get("tipo")
        regla = pp = exigido = None
        if t == "ganador" and c <= FAV_CUOTA_MAX and e >= FAV_EDGE_MIN:
            regla, pp, exigido, imp = "FAVORITO", p, FAV_EDGE_MIN, FAV_IMPORTE
        elif regular and t == "ganador" and c >= NOFAV_CUOTA_MIN:
            q = _justa_ganador(selecciones, sel["jugador"])
            if q is not None:
                w = NOFAV_PESO_MODELO
                pb = mv.sg(w * _logit(p) + (1 - w) * _logit(q))
                if pb * c - 1 >= NOFAV_EDGE_MIN:
                    regla, pp, exigido, imp = "NO_FAV", pb, NOFAV_EDGE_MIN, PRUEBA_IMPORTE
        elif (regular and t == "mas_180" and sel.get("quien") in (1, 2)
              and M180_CUOTA[0] <= c <= M180_CUOTA[1] and M180_EDGE[0] <= e < M180_EDGE[1]):
            regla, pp, exigido, imp = "MAS180", p, M180_EDGE[0], PRUEBA_IMPORTE
        elif (regular and t == "handicap" and float(sel.get("linea", 0)) == HCAP_LINEA
              and c >= HCAP_CUOTA_MIN and e >= HCAP_EDGE_MIN):
            regla, pp, exigido, imp = "HCAP", p, HCAP_EDGE_MIN, PRUEBA_IMPORTE
        if regla:
            out.append({"texto": f"{texto(sel)} ({ETIQUETAS[regla]})", "cuota": c, "p": pp,
                        "ev": _ev(pp, c, exigido, imp), "regla": regla, "sel": sel})
    orden = {"FAVORITO": 0, "NO_FAV": 1, "HCAP": 2, "MAS180": 3}
    out.sort(key=lambda a: (orden[a["regla"]], -a["ev"]["edge"]))
    return out


def linea_doble(fav_a, fav_b):
    """Texto de la combinada de dos FAVORITO: (texto, cuota)."""
    cuota = round(fav_a["cuota"] * fav_b["cuota"], 2)
    imp = f"{DOBLE_IMPORTE:g}".replace(".", ",")
    return (f"🔗 Doble: {fav_a['texto_corto']} + {fav_b['texto_corto']} · cuota "
            f"{cuota:.2f}".replace(".", ",") + f" → {imp} €", cuota)


def resumen(P, selecciones):
    """Texto corto para vigia_log: probabilidades del modelo v3 y cuotas."""
    r = P["rasgos"]
    partes = [f"nivel {r['nivel1']:.1f}-{r['nivel2']:.1f}", f"P(J1) {P['p1']:.2f}"]
    for s in selecciones:
        if s["sel"].get("tipo") == "ganador":
            partes.append(f"J{s['sel']['jugador']} @{s['cuota']:.2f}")
    return " · ".join(partes)
