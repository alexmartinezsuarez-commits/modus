"""
vigia/v3.py - Modelo v3 y reglas de aviso de diciembre de 2026.

Historial: datos_v3/modus_partidos.csv (estadisticas de cada partido de
modussuperseries.com). En cada pasada del vigia se anaden los partidos nuevos
de la web (pocas paginas cada vez) y GitHub guarda la carpeta en su cache
entre pasadas (ver .github/workflows/vigia.yml).

Reglas (probadas con las cuotas historicas de Winamax, jun - dic 2026; edge =
p * cuota - 1). Cada partido avisa una vez con todas las que cumple:

  FAVORITO   ganador, cuota 1,10-1,40 y edge del modelo >= -5 %. Todas las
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
# Por debajo de 1,10 no compensa: 5 EUR para ganar 0,35 y un fallo se come
# 14 aciertos. Quitarlas deja el ROI igual (jun-dic: +8,1 % -> +8,2 %; eran
# 20 de 294 apuestas, +6,6 EUR en total).
FAV_CUOTA_MIN = 1.10
FAV_EDGE_MIN = -0.05
FAV_IMPORTE = 5.0
DOBLE_IMPORTE = 2.5
PRUEBA_IMPORTE = 2.5
NOFAV_CUOTA_MIN = 1.70
NOFAV_EDGE_MIN = 0.10
NOFAV_PESO_MODELO = 0.5
M180_CUOTA = (2.50, 3.50)
M180_EDGE = (0.0, 0.10)
# Tambien el jugador que Winamax da muy por debajo en 180s (cuota 3,50-6,00)
# cuando el modelo le ve un 20 % de edge o mas: jun-dic, 71 apuestas, +37 %
# (5 de 6 meses en positivo; semanas normales +54 % en 41). Aqui el modelo
# acierta: dice 31 %, Winamax 20 % y salio el 30 %.
M180_ALTA_CUOTA = (3.50, 6.00)
M180_ALTA_EDGE = 0.20
HCAP_LINEA = -1.5
HCAP_CUOTA_MIN = 1.70
HCAP_EDGE_MIN = -0.05

ETIQUETAS = {"FAVORITO": "favorito", "NO_FAV": "🧪 no favorito", "MAS180": "🧪 180s",
             "HCAP": "🧪 hándicap", "MOVIMIENTO": "🧪 cuota bajando"}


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

    def ponerse_al_dia_ya(self, ahora):
        """Mira ya los partidos nuevos (sin esperar los PUESTA_AL_DIA_SEG)."""
        self._t_dia = 0.0
        return self.ponerse_al_dia(ahora)

    def jugados_hoy(self, jugador, ahora=None):
        """Partidos de hoy (dia de la web, Reino Unido) del jugador que ya
        estan en el historial."""
        dia = mv.hora_uk(ahora).date().isoformat()
        n = mv.nombre(jugador)
        return sum(1 for r in self.filas.values()
                   if r.get("fecha") == dia and n in (mv.nombre(r.get("p1")), mv.nombre(r.get("p2")))
                   and mv.fila_a_partido(r))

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
        if t == "ganador" and FAV_CUOTA_MIN <= c <= FAV_CUOTA_MAX and e >= FAV_EDGE_MIN:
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
        elif (regular and t == "mas_180" and sel.get("quien") in (1, 2)
              and M180_ALTA_CUOTA[0] <= c < M180_ALTA_CUOTA[1] and e >= M180_ALTA_EDGE):
            regla, pp, exigido, imp = "MAS180", p, M180_ALTA_EDGE, PRUEBA_IMPORTE
        elif (regular and t == "handicap" and float(sel.get("linea", 0)) == HCAP_LINEA
              and c >= HCAP_CUOTA_MIN and e >= HCAP_EDGE_MIN):
            regla, pp, exigido, imp = "HCAP", p, HCAP_EDGE_MIN, PRUEBA_IMPORTE
        if regla:
            out.append({"texto": f"{texto(sel)} ({ETIQUETAS[regla]})", "cuota": c, "p": pp,
                        "ev": _ev(pp, c, exigido, imp), "regla": regla, "sel": sel,
                        "wm": s.get("wm", "")})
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


# ─────────────────────────────────────────────────────────────────────────────
# Recomendaciones con todos sus datos (pestana 'recomendaciones')
# ─────────────────────────────────────────────────────────────────────────────

def p_justa(selecciones, s):
    """Probabilidad de Winamax sin margen de la seleccion s: 1/cuota
    repartida entre las salidas de su mismo mercado (mismo titulo). None si
    el mercado no tiene al menos dos salidas."""
    hermanas = [x for x in selecciones if x.get("titulo") == s.get("titulo") and x.get("cuota")]
    if s.get("titulo") is None or len(hermanas) < 2:
        if s["sel"].get("tipo") == "ganador":
            return _justa_ganador(selecciones, s["sel"]["jugador"])
        return None
    total = sum(1 / x["cuota"] for x in hermanas)
    return (1 / s["cuota"]) / total if total else None


def filas_recomendacion(ap, importes, P, selecciones, base):
    """Filas de 'recomendaciones' de las apuestas `ap` (v3.apuestas) de un
    aviso. importes: los del aviso (recortados al tope). base: fecha, hora,
    inicio, jornada, partido, j1, j2, match_id, semana, origen e id_base."""
    import json
    from vigia.reglas import cuota_minima
    r = P.get("rasgos", {}) if P else {}
    filas = []
    por_json = {json.dumps(s["sel"], sort_keys=True): s for s in selecciones}
    for k, (a, imp) in enumerate(zip(ap, importes)):
        s = por_json.get(json.dumps(a["sel"], sort_keys=True), {"sel": a["sel"], "cuota": a["cuota"]})
        pw = p_justa(selecciones, s)
        minima = cuota_minima(a["p"], a["ev"].get("edge_exigido", 0.0))
        fila = {c: base.get(c, "") for c in ("fecha", "hora", "inicio", "jornada", "partido",
                                             "j1", "j2", "match_id", "semana", "origen")}
        fila.update(
            id=f"{base.get('id_base', '')}-{k + 1}", regla=a["regla"],
            mercado=s.get("nombre") or a["sel"].get("tipo", ""),
            seleccion=a["texto"], cuota=round(a["cuota"], 2),
            cuota_min=round(minima, 2) if minima else "",
            p_modelo=round(a["p"], 4), p_winamax=round(pw, 4) if pw is not None else "",
            edge=round(a["ev"]["edge"], 4), importe=imp,
            nivel_j1=round(r["nivel1"], 1) if "nivel1" in r else "",
            nivel_j2=round(r["nivel2"], 1) if "nivel2" in r else "",
            dif_elo=round(r["delo"] * 100) if "delo" in r else "",
            partidos_j1=r.get("n1", ""), partidos_j2=r.get("n2", ""),
            resultado="", marcador="", beneficio="",
            seleccion_json=json.dumps(a["sel"], sort_keys=True), ids_doble="",
            wm=a.get("wm", ""))
        filas.append(fila)
    return filas


def fila_doble(fav_a, fav_b, base):
    """Fila DOBLE de dos recomendaciones FAVORITO (dicts con id, cuota, p y
    texto_corto); se liquida con el resultado de las dos."""
    cuota = round(fav_a["cuota"] * fav_b["cuota"], 2)
    p = (fav_a["p"] * fav_b["p"]) if fav_a.get("p") and fav_b.get("p") else None
    ia, ib = fav_a.get("id", "?"), fav_b.get("id", "?")
    return {c: base.get(c, "") for c in ("fecha", "hora", "jornada", "semana", "origen")} | {
        "id": f"{ia}+{ib}", "inicio": fav_a.get("inicio", ""),
        "partido": f"{fav_a.get('partido', '')} + {fav_b.get('partido', '')}",
        "regla": "DOBLE", "mercado": "Combinada",
        "seleccion": f"{fav_a['texto_corto']} + {fav_b['texto_corto']}",
        "cuota": cuota, "cuota_min": "", "p_modelo": round(p, 4) if p else "", "p_winamax": "",
        "edge": round(p * cuota - 1, 4) if p else "", "importe": DOBLE_IMPORTE,
        "resultado": "", "marcador": "", "beneficio": "", "ids_doble": f"{ia},{ib}"}


DESDE_V3 = ("2026-12-08", "13:40")   # cuando empezo a avisar el vigia nuevo


def reconstruir_recomendaciones(filas_winamax, motor, desde=DESDE_V3):
    """Las recomendaciones de antes de existir la pestana: lo que dicen las
    reglas con las lecturas que guardo el propio vigia (fuente 'vigia') desde
    `desde` (fecha, hora). Con resultado y beneficio si ya lo tienen."""
    from vigia.registro import num
    propias = [f for f in filas_winamax or [] if f.get("fuente") == "vigia"
               and (str(f.get("fecha")), str(f.get("hora"))[:5]) >= desde]
    if not propias:
        return []
    todas, _ = simulacion_todas_v3(propias, motor)
    filas = []
    for k, f in enumerate(todas):
        imp = num(f.get("importe"))
        fila = {c: f.get(c, "") for c in ("fecha", "hora", "inicio", "jornada", "n_partido",
                                          "partido", "j1", "j2", "mercado", "seleccion",
                                          "cuota", "p_modelo", "edge", "match_id",
                                          "seleccion_json", "resultado", "regla")}
        fila.update(id=f"R{f.get('fecha')}-{f.get('match_id') or k}-{k + 1}", importe=imp,
                    origen="reconstruida", semana="", ids_doble="", marcador="", p_winamax="")
        if fila["resultado"] in ("ganada", "perdida"):
            fila["beneficio"] = round(imp * (num(fila["cuota"]) - 1) if fila["resultado"] == "ganada"
                                      else -imp, 2)
        filas.append(fila)
    return filas


# ─────────────────────────────────────────────────────────────────────────────
# Combinada de favoritos con tiempo (dobles y triples antes de que empiecen)
# ─────────────────────────────────────────────────────────────────────────────
# El vigia mira los partidos que quedan hoy (1 lectura por partido), apunta
# los que cumplen la regla FAVORITO y los junta de 3 en 3 (triple, cuota
# ~1,96) o de 2 en 2 (doble, ~1,58): la ventaja del favorito multiplicada.
# Una pata solo se lee cuando sus dos jugadores ya han jugado sus partidos
# previos de hoy y el modelo los tiene. Leyendo antes (en cuanto abre
# Winamax, con el modelo de por la manana) la ventaja casi desaparece
# (jun-dic: favorito +3 % en vez de +8 %, triple +13 % en vez de +42 %).
# Asi salen pocas (en 90 dias, unas 2 triples y 14 dobles). Cada pata
# sigue teniendo su aviso de 5 EUR.
COMBI_IMPORTE = 2.5
COMBI_MIN_ANTES = 20      # solo patas que empiezan dentro de 20 min o mas
COMBI_CADA_MIN = 5        # cada cuanto se buscan favoritos con tiempo (no gasta si no hay que leer)
COMBI_LISTO_MIN = 25      # simulacion: el modelo tiene un partido ~25 min despues de empezar
COMBI_ESPERA_MIN = 60     # una doble se manda ya si su primera pata empieza antes de esto
COMBI_MAX_LECTURAS = 2    # lecturas de cada partido (la 2.a si aun no tenia cuotas)
COMBI_LISTA_MIN = 60      # la lista de partidos de OddsPapi, como mucho cada hora (si falta leer alguno)
REGLAS_COMBINADA = ("DOBLE", "TRIPLE")


def agrupar_combinadas(patas, ahora_ts, quedan_por_leer=False):
    """patas: FAVORITO con tiempo, ordenadas por hora ({t, ...}). Devuelve
    las combinadas que tocan ya: de 3 en 3 y, si sobran 2, una doble si su
    primera pata empieza en menos de COMBI_ESPERA_MIN o no queda ningun
    partido por leer (si no, se espera por si llega una tercera). Si sobra
    una, espera."""
    patas = sorted(patas, key=lambda p: p["t"])
    n3 = len(patas) - len(patas) % 3
    grupos = [patas[i:i + 3] for i in range(0, n3, 3)]
    resto = patas[n3:]
    if len(resto) == 2 and (not quedan_por_leer
                            or resto[0]["t"] - ahora_ts < COMBI_ESPERA_MIN * 60):
        grupos.append(resto)
    return grupos


def _coma(x):
    return f"{x:.2f}".replace(".", ",")


def texto_combinada(patas):
    """(titulo, texto, cuota, cuota_min) del aviso de una combinada."""
    from math import prod
    cuota = round(prod(p["cuota"] for p in patas), 2)
    minima = round(prod(p["cuota_min"] for p in patas), 2)
    nombre = "Triple" if len(patas) == 3 else "Doble"
    titulo = f"🔗 {nombre} de favoritos · cuota {_coma(cuota)}"
    lineas = [f"✅ {p['texto_corto']} ({p['partido_corto']}, {p['hora']}) @{_coma(p['cuota'])}"
              for p in patas]
    imp = f"{COMBI_IMPORTE:g}".replace(".", ",")
    lineas.append(f"{nombre}: cuota {_coma(cuota)} · aguanta hasta {_coma(minima)} → {imp} €")
    return titulo, "\n".join(lineas), cuota, minima


def fila_combinada(patas, base):
    """Fila DOBLE / TRIPLE de 'recomendaciones' (se liquida con sus patas,
    apuntadas aparte como regla PATA con importe 0)."""
    from math import prod
    cuota = round(prod(p["cuota"] for p in patas), 2)
    p = prod(x["p"] for x in patas)
    return {c: base.get(c, "") for c in ("fecha", "hora", "jornada", "semana", "origen")} | {
        "id": "+".join(x["id"] for x in patas), "inicio": min(x.get("inicio", "") for x in patas),
        "partido": " + ".join(x["partido"] for x in patas),
        "regla": "TRIPLE" if len(patas) == 3 else "DOBLE", "mercado": "Combinada",
        "seleccion": " + ".join(x["texto_corto"] for x in patas),
        "cuota": cuota, "cuota_min": round(prod(x["cuota_min"] for x in patas), 2),
        "p_modelo": round(p, 4), "p_winamax": "", "edge": round(p * cuota - 1, 4),
        "importe": COMBI_IMPORTE, "resultado": "", "marcador": "", "beneficio": "",
        "ids_doble": ",".join(x["id"] for x in patas)}



# ─────────────────────────────────────────────────────────────────────────────
# Regla de prueba MOVIMIENTO: seguir el dinero
# ─────────────────────────────────────────────────────────────────────────────
# Ganador o handicap +-1,5 con cuota 1,40-2,50 que ha BAJADO al menos un
# 0,5 % desde que Winamax abrio el partido, mirado una vez entre 90 y 40
# min antes. Historico (jun-dic, cuota de 1 h antes): ganador +13,9 % en 97
# apuestas, handicap +12,3 % en 60; positiva en las dos mitades del ano.
# Al cierre ya casi no queda ventaja (+2,7 %): hay que llegar pronto.
MOV_CUOTA = (1.40, 2.50)
MOV_BAJADA_MIN = 0.005
MOV_ANTES_MIN = (40, 90)      # se mira una vez, entre 90 y 40 min antes
MOV_ABIERTA_MIN = 30          # y solo si Winamax abrio el partido hace 30 min o mas
MOV_CADA_MIN = 5
MOV_IMPORTE = 2.5


def apuestas_movimiento(sel_ahora, sel_apertura, P, texto):
    """Apuestas de la regla MOVIMIENTO: las selecciones de ganador o
    handicap +-1,5 con cuota 1,40-2,50 que han bajado >= 0,5 % desde la
    apertura. sel_*: selecciones (vigia.boton.preparar) de la ultima cuota y
    de la de apertura. P: probabilidades v3 (solo informativas)."""
    import json
    apertura = {json.dumps(s["sel"], sort_keys=True): s["cuota"] for s in sel_apertura}
    out = []
    for s in sel_ahora:
        sel, c = s["sel"], s["cuota"]
        t = sel.get("tipo")
        if not (t == "ganador" or (t == "handicap" and abs(float(sel.get("linea", 0))) == 1.5)):
            continue
        if not c or not (MOV_CUOTA[0] <= c <= MOV_CUOTA[1]):
            continue
        c0 = apertura.get(json.dumps(sel, sort_keys=True))
        if not c0 or c > c0 * (1 - MOV_BAJADA_MIN):
            continue
        p = (mv.prob_seleccion(P, sel) if P else None) or 1 / c
        out.append({"texto": f"{texto(sel)} ({ETIQUETAS['MOVIMIENTO']})", "cuota": c,
                    "cuota_apertura": c0, "p": p, "ev": _ev(p, c, 0.0, MOV_IMPORTE),
                    "regla": "MOVIMIENTO", "sel": sel, "wm": s.get("wm", "")})
    out.sort(key=lambda a: a["cuota"] / a["cuota_apertura"])
    return out


def texto_movimiento(n1, n2, hora, ap):
    """(titulo, texto) del aviso de la regla MOVIMIENTO."""
    from vigia.aviso import nombre_corto
    titulo = f"📉 {nombre_corto(n1)} – {nombre_corto(n2)}" + (f" · {hora}" if hora else "")
    imp = f"{MOV_IMPORTE:g}".replace(".", ",")
    lineas = []
    for a in ap:
        baja = (a["cuota"] / a["cuota_apertura"] - 1) * 100
        lineas.append(f"✅ {a['texto']} → {imp} €")
        lineas.append(f"cuota {_coma(a['cuota'])} · abrió a {_coma(a['cuota_apertura'])} "
                      f"({baja:+.0f} %)".replace(".", ",") + f" · modelo {a['p'] * 100:.0f} %")
    lineas.append("Vale mientras siga por debajo de la cuota de apertura.")
    return titulo, "\n".join(lineas)


def _listo_desde(partidos):
    """Funcion apuesta -> (inicio, listo): hora del partido (Reino Unido) y
    desde cuando el modelo ya tiene los partidos previos de hoy de sus dos
    jugadores (None si es el primero de los dos)."""
    por_dia = {}
    for m in partidos or []:
        por_dia.setdefault(m["t"].date(), []).append(m)

    def listo(a):
        t = _hora_consulta(a)
        if t is None:
            return None
        t += timedelta(minutes=10)
        js = {mv.nombre(a.get("j1")), mv.nombre(a.get("j2"))}
        prev = [m["t"] for m in por_dia.get(t.date(), [])
                if m["t"] < t - timedelta(minutes=5) and js & {mv.nombre(m["p1"]), mv.nombre(m["p2"])}]
        return t, (max(prev) + timedelta(minutes=COMBI_LISTO_MIN) if prev else None)
    return listo


def _grupos_al_dia(favs, listo):
    """Las combinadas que habria mandado el vigia un dia: en cada momento,
    con las patas ya listas que empiezan dentro de COMBI_MIN_ANTES o mas
    (de 3 en 3; si quedan 2, una doble cuando la primera empieza en menos
    de COMBI_ESPERA_MIN)."""
    patas = []
    for a in favs:
        r = listo(a)
        if r is not None:
            patas.append({"a": a, "t": r[0], "listo": r[1] or r[0] - timedelta(hours=12)})
    usadas, grupos = set(), []
    momentos = sorted({p["listo"] for p in patas}
                      | {p["t"] - timedelta(minutes=COMBI_ESPERA_MIN) for p in patas})
    for tau in momentos:
        pool = sorted((p for i, p in enumerate(patas) if i not in usadas
                       and p["listo"] <= tau and p["t"] >= tau + timedelta(minutes=COMBI_MIN_ANTES)),
                      key=lambda p: p["t"])
        idx = {id(p): i for i, p in enumerate(patas)}
        while len(pool) >= 3:
            g, pool = pool[:3], pool[3:]
            grupos.append(g)
            usadas |= {idx[id(p)] for p in g}
        if len(pool) == 2 and pool[0]["t"] - tau <= timedelta(minutes=COMBI_ESPERA_MIN):
            grupos.append(pool)
            usadas |= {idx[id(p)] for p in pool}
    return grupos


def combinadas_simuladas(apuestas, partidos=None):
    """Dobles y triples con las FAVORITO de cada dia de una simulacion
    (simulacion_todas_v3). Con partidos (motor.partidos_ordenados()), como
    las manda el vigia: solo patas cuyos jugadores ya han jugado sus
    partidos previos de hoy. Sin partidos, todas las del dia en orden de
    hora, de 3 en 3 y, si sobran 2, una doble. Ganan si ganan todas sus
    patas; pierden en cuanto pierde una."""
    from math import prod
    from vigia.registro import num
    por_dia = {}
    for a in apuestas:
        if a.get("regla") == "FAVORITO":
            por_dia.setdefault(str(a.get("fecha")), []).append(a)
    listo = _listo_desde(partidos) if partidos is not None else None
    out = []
    for fecha, favs in sorted(por_dia.items()):
        favs.sort(key=lambda a: (str(a.get("inicio") or ""), str(a.get("hora") or "")))
        if listo is not None:
            grupos = _grupos_al_dia(favs, listo)
        else:
            grupos = agrupar_combinadas([{"t": i, "a": a} for i, a in enumerate(favs)], -1e18)
        for g in grupos:
            legs = [x["a"] for x in g]
            res = [x.get("resultado") for x in legs]
            cuota = round(prod(num(x.get("cuota")) for x in legs), 2)
            p = prod(num(x.get("p_modelo")) for x in legs)
            limpio = lambda t: str(t or "").replace(f" ({ETIQUETAS['FAVORITO']})", "")  # noqa: E731
            out.append({
                "fecha": fecha, "hora": legs[0].get("hora", ""), "inicio": legs[0].get("inicio", ""),
                "partido": " + ".join(str(x.get("partido", "")) for x in legs),
                "regla": "TRIPLE" if len(legs) == 3 else "DOBLE", "mercado": "Combinada",
                "seleccion": " + ".join(limpio(x.get("seleccion")) for x in legs),
                "cuota": cuota, "p_modelo": round(p, 4), "edge": round(p * cuota - 1, 4),
                "importe": COMBI_IMPORTE,
                "resultado": ("perdida" if "perdida" in res
                              else "ganada" if all(r == "ganada" for r in res) else "")})
    return out
