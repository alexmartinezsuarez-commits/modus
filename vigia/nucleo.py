"""
vigia/nucleo.py - Logica del vigia de cuotas minimas: datos del modelo,
hora estimada de cada partido, avisos y liquidacion de las apuestas.

No hace ninguna peticion a Winamax. Todo se inyecta (hoja, notificador,
fuente de datos, reloj y, si hay clave, el cliente de OddsPapi) para poder
probarlo sin red.

Con OddsPapi (ODDSPAPI_KEY) el vigia trabaja con las cuotas reales de
Winamax: un partido esta listo cuando los partidos anteriores de sus dos
jugadores estan terminados en la hoja Y sus estadisticas ya los cuentan
(vigia/frescura.py), y es de los dos siguientes del cartel (Winamax publica
sus cuotas unos dos partidos antes). Desde ese momento y hasta que empieza
pide sus cuotas cada API_CADA_MIN minutos, como mucho API_MAX_POR_PARTIDO
veces; guarda la primera lectura (cuotas_winamax, para las estadisticas) y
avisa en cuanto alguna llega a tu edge. Asi cabe en el plan de 5.000
peticiones al mes (~115 partidos por semana: unas 3.000).
"""

import logging
import time
from datetime import datetime, timedelta
from urllib.parse import quote
from zoneinfo import ZoneInfo

from modelo import datos as md
from modelo.motor import calcular_partido
from modelo.volatilidad import nivel_volatilidad
from vigia import aviso, cuotas, reglas, registro
from vigia.horario import dia_jornada, fecha_jornada, inicio_jornada, toca_avisar
from vigia.nombres import emparejar, mismo_jugador

log = logging.getLogger(__name__)

MESES = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic")
MADRID = ZoneInfo("Europe/Madrid")

# Peticiones a OddsPapi (plan de 5.000 al mes)
API_CADA_MIN = 3             # minutos entre lecturas del mismo partido
API_MAX_POR_PARTIDO = 6      # lecturas como mucho de cada partido
API_PARTIDOS_CADA_MIN = 180  # la lista de partidos (sus id) no cambia: cada 3 h
API_PARTIDOS_REINTENTO_MIN = 15   # si falta un partido en la lista, otra como mucho cada 15 min
API_PAUSA_SI_FALLA_MIN = 30  # sin peticiones o clave mala: pausa y se reintenta a los 30 min
API_LISTA_SIN_CUOTAS_MIN = 5    # si Winamax aun no tiene cuotas, la lista se mira cada 5 min
API_ANTES_MIN = 10           # no se gasta nada en un partido hasta 10 min antes de su hora...
V3_ESPERA_HASTA_MIN = 3      # si al modelo le falta el ultimo partido de un jugador, se espera hasta 3 min antes
# ...o hasta que el partido anterior del cartel este en juego o terminado (en Modus
# cada partido empieza al acabar el anterior: asi no se escapan los que se adelantan)


def ahora_madrid():
    return datetime.now(MADRID)


def minutos_para_empezar(fixture, ahora):
    """Minutos hasta la hora de inicio del partido segun OddsPapi (puede
    ser negativo: en Modus los partidos empiezan cuando acaba el anterior),
    o None si no la da."""
    try:
        inicio = datetime.fromisoformat(str(fixture.get("startTime")).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return (inicio - ahora).total_seconds() / 60


def _pronto(fixture, ahora):
    m = minutos_para_empezar(fixture, ahora)
    return m is None or m <= API_ANTES_MIN


def apellido(n):
    return n.split()[-1] if n else n


def _vol_num(v):
    """Indice de volatilidad como numero (2 decimales) o '' sin dato."""
    return round(float(str(v).replace(",", ".")), 2) if nivel_volatilidad(v) else ""


def enlace_app(app_url, j1, j2):
    """Enlace a Value Bets con el partido elegido (J1 = primero del cartel)."""
    return (f"{app_url}/?seccion=value&j1={quote(j1, safe='')}"
            f"&j2={quote(j2, safe='')}")


# ─────────────────────────────────────────────────────────────────────────────
# DATOS DEL MODELO (misma fuente que Value Bets: "Forma reciente")
# ─────────────────────────────────────────────────────────────────────────────

class DatosSheet:
    """Jugadores ('Forma reciente', recargados cada `recarga_seg` segundos)
    y estado de los partidos del dia de jornada (en cada vuelta).

    lector: funcion jornada -> filas que lee la pestana por la API de Google
    (HojaGoogle.leer_jornada). El CSV publicado va con varios minutos de
    retraso; sin lector, o si la API falla, se usa el CSV."""

    def __init__(self, recarga_seg=300, lector=None, historico=None):
        self.recarga_seg = recarga_seg
        self.lector = lector
        # historico: funcion -> filas de la pestana 'Historico' (semanas
        # anteriores): ajusta la volatilidad y completa a los jugadores con
        # pocos datos esta semana (modelo/historico.py)
        self.historico = historico
        self.fuente = "API" if lector else "CSV"
        self._t = 0.0
        self.jugadores = {}
        self.calendario = {}   # jornada -> partidos_de_jornada
        self.jornada_hoy = None
        self._lineas = {}      # jornada -> filas leidas en la ultima vuelta
        self._stats = {}
        self._hist, self._hist_t = None, 0.0

    def edad(self):
        """Segundos desde la ultima recarga de los jugadores."""
        return time.time() - self._t

    def stats_jornada(self, jornada):
        """Estadisticas de los jugadores en esa jornada (n_partidos...), de
        las filas ya leidas en esta vuelta si las hay (por la API: al
        momento) o del CSV publicado."""
        if jornada not in self._stats:
            st = md.jugadores_desde_lineas(jornada, self._lineas.get(jornada))
            self._stats[jornada] = st or md.cargar_jugadores(jornada)
        return self._stats[jornada]

    def lineas(self, jornada):
        if self.lector:
            try:
                filas = self.lector(jornada)
                self.fuente = "API"
                return filas
            except Exception as e:
                if self.fuente != "CSV (la API fallo)":
                    log.warning("La API de Google no lee %s (%s): uso el CSV publicado",
                                jornada, e)
                self.fuente = "CSV (la API fallo)"
        return md.descargar_lineas(jornada)

    def refrescar(self, ahora, forzar=False):
        """Estado de los partidos en cada llamada; jugadores cada
        recarga_seg. Devuelve True si se han recargado los jugadores."""
        dia = dia_jornada(ahora)
        if not forzar and time.time() - self._t < self.recarga_seg:
            self._lineas = {j: self.lineas(j) for j in md.jornadas_del_dia(dia)}
            self._stats = {}
            self.calendario = {j: md.partidos_de_jornada(l) for j, l in self._lineas.items()}
            return False
        # Igual que data_loading.cargar_forma_reciente: la jornada que toca
        # por hora, solo si ya tiene datos; volatilidad ajustada y semanas
        # anteriores con poco peso.
        from modelo import historico as mh
        ref, hist = None, {}
        if self.historico:
            try:
                if self._hist is None or time.time() - self._hist_t >= self.recarga_seg:
                    self._hist, self._hist_t = self.historico(), time.time()
                filas = self._hist
                ref = mh.referencia_volatilidad([f.get("Volatilidad") for f in filas])
                hist = mh.resumen_historico(filas, antes_de=mh.sabado_de_la_semana(dia), ref=ref)
            except Exception as e:
                log.warning("No se pudo leer el Historico: %s", e)
        # Filas de las jornadas de hoy (por la API: al momento). Sirven para el
        # estado de los partidos y para las estadisticas de hoy.
        self._lineas = {j: self.lineas(j) for j in md.jornadas_del_dia(dia)}
        self._stats = {}
        jornada = md.jornada_por_hora(ahora)
        hoy = mh.ajustar_jugadores(self.stats_jornada(jornada), ref) if jornada else {}
        self.jornada_hoy = jornada if hoy else None
        resumen = mh.ajustar_jugadores(md.cargar_jugadores("Resumen Semanal"), ref)
        if not resumen:
            jugadores = hoy
        elif not self.jornada_hoy:
            jugadores = resumen
        else:
            jugadores = md.combinar_forma_reciente(resumen, hoy)
        self.calendario = {j: md.partidos_de_jornada(l) for j, l in self._lineas.items()}
        if hist:
            nombres = {n for ps in self.calendario.values() for p in ps for n in (p["j1"], p["j2"])}
            jugadores = mh.combinar_con_historico(jugadores, hist, nombres_extra=sorted(nombres))
        if jugadores:
            self.jugadores = jugadores
        self._t = time.time()
        return True


# ─────────────────────────────────────────────────────────────────────────────
# VIGIA
# ─────────────────────────────────────────────────────────────────────────────

def _botones_winamax(match_id, apuestas):
    """Botones del aviso para Winamax: la web del partido y, si OddsPapi dio
    los ids de Winamax de la primera apuesta, «Boleto (app)», que abre la app
    de Winamax con esa apuesta ya en el boleto."""
    from vigia.boton import enlace_boleto_app, enlace_web_winamax
    botones = [("Winamax", enlace_web_winamax(match_id))]
    wm = next((a.get("wm") for a in apuestas or [] if a.get("wm")), None)
    app = enlace_boleto_app(match_id, wm)
    if app:
        botones.append(("Boleto (app)", app))
    return botones


class Vigia:
    def __init__(self, hoja, notificador, datos, ajustes, reloj=ahora_madrid, api=None, v3=None):
        self.hoja = hoja
        self.api = api              # vigia.oddspapi.Cliente, o None
        self.v3 = v3                # vigia.v3.MotorV3 (reglas de dic 2026), o None = reglas viejas
        self._favoritos = {}        # partido -> apuesta FAVORITO avisada hoy (para la doble)
        self._v3_anotados = set()   # partidos con su linea 'v3' ya en vigia_log
        self._recom_revisadas = False   # 'recomendaciones' reconstruida (una vez)
        self._combi_t = None        # ultima busqueda de favoritos con tiempo
        self._combi_patas = {}      # partido -> FAVORITO leido con tiempo, o False si no lo es
        self._combi_lecturas = {}   # partido -> lecturas gastadas buscando combinadas
        self._v3_forzado = None     # ultima vez que se pidieron al momento los partidos nuevos del v3
        self._combi_usados = set()  # partidos que ya van en una combinada avisada hoy
        self._mov_t = None          # ultima vuelta de la regla MOVIMIENTO
        self._mov_hechos = set()    # partidos ya mirados para MOVIMIENTO
        self._guardados = set()     # partidos con su lectura ya guardada
        self._esperas = {}          # partido -> por que aun no esta listo
        self._cerrados = set()      # partidos que ya empezaron (OddsPapi)
        self._semana = {}           # jornadas de dias anteriores (no cambian)
        self._lecturas = {}         # partido -> (lecturas pedidas, hora de la ultima)
        self._lista, self._lista_t = None, None   # partidos de OddsPapi y cuando
        self._api_parada = None     # hasta cuando no se usa OddsPapi (fallo definitivo)
        self._avisos_api = set()    # fallos de OddsPapi ya avisados al movil (fecha, motivo)
        self._siguientes = set()    # partidos cuyo anterior del cartel ya esta en juego o terminado
        self.notif = notificador
        self.datos = datos
        self.aj = ajustes
        self.reloj = reloj
        self._dia = None
        self._avisados = set()
        self._descartados = {}
        self._anotados = {}   # partido -> ultimo motivo de descarte en vigia_log

    @staticmethod
    def _partido(jornada, p):
        """Nombre del partido en vigia_log: 'J1 vs J2 (Grupo C Jueves, 3)'.
        Jornada y posicion lo identifican aunque la pareja se repita."""
        return f"{p['j1']} vs {p['j2']} ({jornada}, {p['orden'] + 1})"

    def _log(self, tipo, partido="", detalle=""):
        ahora = self.reloj()
        self.hoja.log({"fecha": fecha_jornada(ahora),
                       "hora": ahora.strftime("%H:%M:%S"), "tipo": tipo,
                       "partido": partido, "detalle": detalle})

    def _cargar_dia(self, fecha):
        """Al cambiar de dia (o arrancar), recupera de vigia_log los partidos
        ya avisados hoy para no repetir avisos si el vigia se reinicia."""
        self._dia = fecha
        self._descartados = {}
        self._favoritos = {}
        self._combi_t, self._combi_patas, self._combi_lecturas = None, {}, {}
        del_dia = self.hoja.log_del_dia(fecha)
        self._avisados = {d.get("partido", "") for d in del_dia if d.get("tipo") == "aviso"}
        # Patas de las combinadas ya avisadas hoy (por si el vigia se reinicia)
        self._combi_usados = {c for d in del_dia if d.get("tipo") == "combinada"
                              for c in str(d.get("partido", "")).split(" | ") if c}
        self._mov_t = None
        self._mov_hechos = {d.get("partido", "") for d in del_dia if d.get("tipo") == "movimiento"}
        self._anotados = {d.get("partido", ""): d.get("detalle", "") for d in del_dia
                          if d.get("tipo") == "descartado"}

    def _ya_avisado(self, clave, fecha):
        """Otro vigia (el del portatil o el de GitHub) puede haber avisado de
        este partido despues de que este arrancara: se mira vigia_log justo
        antes de mandar el aviso."""
        if clave in self._avisados:
            return True
        if any(d.get("tipo") == "aviso" and d.get("partido") == clave
               for d in self.hoja.log_del_dia(fecha)):
            self._avisados.add(clave)
            return True
        return False

    def _descartar(self, clave, partido, motivo):
        self._descartados[clave] = motivo
        # Se anota una vez por motivo (aunque se reevalue o se relance el vigia)
        if self._anotados.get(clave) != motivo:
            self._anotados[clave] = motivo
            log.info("Descartado %s: %s", partido, motivo)
            self._log("descartado", partido, motivo)

    # ── un ciclo ───────────────────────────────────────────────────────
    def ciclo(self):
        """Una vuelta. Devuelve cuantos partidos de hoy quedan sin empezar."""
        ahora = self.reloj()
        fecha = fecha_jornada(ahora)
        if fecha != self._dia:
            self._cargar_dia(fecha)
        if self.datos.refrescar(ahora):
            self._descartados.clear()   # con datos nuevos se reevalua
            try:
                self.liquidar()
            except Exception:
                log.exception("Error liquidando")

        if self.v3 is not None:
            try:
                self.v3.ponerse_al_dia(ahora)
            except Exception:
                log.exception("v3: error bajando partidos nuevos")
            try:
                self._reconstruir_recomendaciones()
            except Exception:
                log.exception("No se pudieron reconstruir las recomendaciones")
        dia = dia_jornada(ahora)
        if self.api:
            pendientes = self._ciclo_api(ahora, fecha)
            self.hoja.volcar_log()
            return pendientes
        pendientes = 0
        for jornada, lista in self.datos.calendario.items():
            inicio = inicio_jornada(jornada, dia) or ahora
            for idx, p in enumerate(lista):
                if p["estado"] != "pendiente":
                    continue
                pendientes += 1
                avisar, hora = toca_avisar(lista, idx, inicio, ahora,
                                           self.aj.aviso_min_antes)
                if not avisar:
                    continue
                try:
                    self.evaluar(jornada, p, hora, fecha)
                except Exception as e:  # un partido no tumba el ciclo
                    log.exception("Error con %s vs %s", p["j1"], p["j2"])
                    self._log("error", f"{p['j1']} vs {p['j2']}", repr(e)[:300])
        self.hoja.volcar_log()
        return pendientes

    def evaluar(self, jornada, p, hora_inicio, fecha):
        """Avisa del partido (una sola vez) con sus cuotas minimas.
        hora_inicio: hora conocida del partido, o None si es "el siguiente"."""
        partido = clave = self._partido(jornada, p)
        if clave in self._avisados or clave in self._descartados:
            return
        db = {v["nombre_original"]: v for v in self.datos.jugadores.values()}
        n1, n2 = emparejar(p["j1"], list(db)), emparejar(p["j2"], list(db))
        if not n1 or not n2 or n1 == n2:
            falta = [c for c, n in ((p["j1"], n1), (p["j2"], n2)) if not n]
            return self._descartar(clave, partido,
                                   f"no esta en los datos: {', '.join(falta) or n1}")
        d1, d2 = db[n1], db[n2]   # J1 = primero del cartel
        req = reglas.requisito_volatilidad(d1.get("volatilidad"), d2.get("volatilidad"))
        if not req["ok"]:
            return self._descartar(clave, partido, req["motivo"])
        if d1.get("PR", 0) <= 0 or d2.get("PR", 0) <= 0:
            return self._descartar(clave, partido, "sin Puntuacion Global")

        if self._ya_avisado(clave, fecha):
            return
        calc = calcular_partido(d1, d2, j1_saca_primero=True)
        filas = cuotas.tabla(calc, n1, n2, req["edge_min"], req["rebaja"],
                             banca=registro.banca_actual(self.hoja.alertas()))
        ahora = self.reloj()
        hora = hora_inicio.strftime("%H:%M") if hora_inicio else "siguiente"
        v1 = nivel_volatilidad(d1.get("volatilidad")) or ""
        v2 = nivel_volatilidad(d2.get("volatilidad")) or ""
        self.hoja.anadir_cuotas([{
            "fecha": fecha, "hora": ahora.strftime("%H:%M"),
            "inicio_estimado": hora, "jornada": jornada, "orden": p["orden"] + 1,
            "j1": n1, "j2": n2, "vol_j1": v1, "vol_j2": v2,
            "mercado": f["nombre_mercado"], "seleccion": f["texto"],
            "p": round(f["p"], 4), "cuota_justa": f["justa"],
            "cuota_min_aviso": f["aviso"], "cuota_min_10": f["eur_10"],
            "cuota_min_15": f["eur_15"] or "", "cuota_min_verde": f["verde"] or "",
            "edge_exigido": round(req["edge_min"], 4),
        } for f in filas])

        partes = cuotas.resumen_aviso(filas, n1, n2)
        cuando = hora if hora_inicio else "Siguiente:"
        texto = f"🎯 {cuando} {apellido(n1)} vs {apellido(n2)} · " + " · ".join(partes)
        if req["rebaja"]:
            texto += (f" · ⚠️ vol {req['vol']:.1f}: edge ≥{req['edge_min']*100:.0f} %"
                      .replace(".", ","))
        texto = texto[:199]
        self.notif.enviar(texto, enlace=enlace_app(self.aj.app_url, n1, n2))
        self._avisados.add(clave)
        self._log("aviso", partido, texto)
        self.hoja.volcar_log()   # cuanto antes, para que el otro vigia lo vea
        log.info("AVISO %s", texto)

    # ── con OddsPapi: cuotas reales de Winamax ───────────────────────────
    def _espera(self, clave, motivo):
        if self._esperas.get(clave) != motivo:
            log.info("Esperando %s: %s", clave, motivo)
        self._esperas[clave] = motivo

    def _ciclo_api(self, ahora, fecha):
        """Una vuelta con OddsPapi. Devuelve cuantos partidos quedan sin empezar."""
        from vigia.frescura import partido_anterior
        if self.v3 is not None:
            try:
                self._combinadas(ahora, fecha)
            except Exception as e:   # la combinada no tumba el ciclo
                log.exception("Error buscando combinadas")
                self._log("error", "combinada", repr(e)[:300])
            try:
                self._movimientos(ahora, fecha)
            except Exception as e:   # tampoco la regla MOVIMIENTO
                log.exception("Error con la regla MOVIMIENTO")
                self._log("error", "movimiento", repr(e)[:300])
        listos, pendientes = [], set()
        self._siguientes = set()
        for jornada, lista in self.datos.calendario.items():
            sin_empezar = [p["orden"] for p in lista if p["estado"] == "pendiente"]
            for p in lista:
                if p["estado"] != "pendiente":
                    continue
                clave = self._partido(jornada, p)
                pendientes.add(clave)
                if (clave in self._descartados or clave in self._cerrados
                        or clave in self._avisados):
                    continue
                fr = partido_anterior(lista, p["j1"], p["j2"], self.datos.stats_jornada(jornada))
                faltan = [f"{r['jugador']}: {r['texto']}" for r in fr if not r["ok"]]
                if faltan:
                    self._espera(clave, "; ".join(faltan))
                elif sin_empezar.index(p["orden"]) > 1:
                    self._espera(clave, "faltan más de dos partidos para el suyo")
                else:
                    listos.append((jornada, p, clave))
                    anteriores = [q for q in lista if q["orden"] < p["orden"]]
                    if (sin_empezar.index(p["orden"]) == 0 and anteriores
                            and max(anteriores, key=lambda q: q["orden"])["estado"]
                            in ("en_juego", "terminado")):
                        self._siguientes.add(clave)
        # Los que empezaron sin llegar a avisar: por que (para ver retrasos)
        for clave in [c for c in self._esperas if c not in pendientes]:
            motivo = self._esperas.pop(clave)
            if clave not in self._avisados:
                self._log("sin aviso", clave, f"empezó esperando: {motivo}"[:300])
        if not listos:
            return len(pendientes)
        # El modelo, con las estadisticas recien leidas (incluyen sus ultimos partidos)
        if self.datos.edad() > 50:
            self.datos.refrescar(ahora, forzar=True)
        if self._api_parada and ahora < self._api_parada:
            if getattr(self.aj, "avisos_sin_api", False):
                return self._sin_api(listos, fecha, len(pendientes))
            return len(pendientes)
        listos = [x for x in listos if self._toca_leer(x[2], ahora)]
        if not listos:
            return len(pendientes)
        from vigia.oddspapi import ErrorOddsPapi, buscar_partido
        try:
            # La lista de partidos (sus id) se pide poco: cada 3 h, o antes si
            # falta alguno de los listos (como mucho cada 15 min)
            edad = (ahora - self._lista_t).total_seconds() / 60 if self._lista_t else None
            encontrados = [buscar_partido(self._lista, p["j1"], p["j2"])
                           for _, p, _ in listos] if self._lista is not None else []
            falta = any(f is None for f in encontrados)
            # hasOdds de la lista (con bookmakers=winamax): si Winamax aun no
            # tiene cuotas, se mira la lista (1 peticion para todos) en vez
            # de gastar una lectura por partido
            sin_cuotas = any(f is not None and f.get("hasOdds") is False
                             and (x[2] in self._siguientes or _pronto(f, ahora))
                             for f, x in zip(encontrados, listos))
            if (edad is None or edad >= API_PARTIDOS_CADA_MIN
                    or (falta and edad >= API_PARTIDOS_REINTENTO_MIN)
                    or (sin_cuotas and edad >= API_LISTA_SIN_CUOTAS_MIN)):
                self._lista, self._lista_t = self.api.partidos(ahora), ahora
            partidos = self._lista
        except ErrorOddsPapi as e:
            log.warning("OddsPapi: %s", e)
            self._descartar("oddspapi", "", f"OddsPapi: {e}")
            self._descartados.pop("oddspapi", None)   # se reintenta en la siguiente
            if e.definitivo:
                return self._parar_api(e, ahora, listos, fecha, len(pendientes))
            return len(pendientes)
        for i, (jornada, p, clave) in enumerate(listos):
            try:
                self.evaluar_api(jornada, p, clave, fecha, partidos)
            except ErrorOddsPapi as e:
                if e.definitivo:
                    return self._parar_api(e, ahora, listos[i:], fecha, len(pendientes))
                self._espera(clave, f"OddsPapi: {e}")
            except Exception as e:  # un partido no tumba el ciclo
                log.exception("Error con %s", clave)
                self._log("error", clave, repr(e)[:300])
        return len(pendientes)

    def _parar_api(self, error, ahora, listos, fecha, pendientes):
        """Sin peticiones en el plan, clave mala o plan que no cubre la
        peticion: no se usa OddsPapi durante API_PAUSA_SI_FALLA_MIN minutos.
        Te llega UN aviso al movil con el motivo exacto (uno por dia y
        motivo). Solo con AVISOS_SIN_API=1 se avisa con cuotas minimas."""
        self._api_parada = ahora + timedelta(minutes=API_PAUSA_SI_FALLA_MIN)
        con_minimas = getattr(self.aj, "avisos_sin_api", False)
        que = "avisos con cuotas mínimas" if con_minimas else "sin avisos"
        self._log("error", "", f"OddsPapi: {error}. {que.capitalize()}; "
                               f"se reintenta a las {self._api_parada:%H:%M}")
        motivo = (fecha, str(error).split("(")[0].strip())
        if motivo not in self._avisos_api:
            self._avisos_api.add(motivo)
            from vigia.oddspapi import SinCupo
            if isinstance(error, SinCupo):
                texto = self._texto_sin_cupo(ahora, con_minimas)
            else:
                texto = (f"⚠️ Vigía: OddsPapi falla: {error}. {que.capitalize()} hasta las "
                         f"{self._api_parada:%H:%M}; luego lo reintenta.")
            try:
                self.notif.enviar(texto[:199])
            except Exception:
                log.exception("No se pudo avisar del fallo de OddsPapi")
        if con_minimas:
            return self._sin_api(listos, fecha, pendientes)
        return pendientes

    def _texto_sin_cupo(self, ahora, con_minimas):
        """Aviso de cupo agotado: cuantas se han gastado y cuando vuelven
        (fecha estimada; /account no gasta peticiones)."""
        usadas = limite = renueva = None
        try:
            usadas, limite, renueva = self.api.cupo(ahora)
        except Exception as e:
            log.warning("No se pudo leer la cuenta de OddsPapi: %s", e)
        gasto = f" (gastadas {usadas} de {limite})" if usadas is not None and limite else ""
        cuando = (f"hasta que se renueve el cupo, hacia el {renueva.day} "
                  f"{MESES[renueva.month - 1]}" if renueva
                  else "hasta que se renueve el cupo del plan")
        mientras = ("Mientras, avisos con cuotas mínimas" if con_minimas
                    else "Sin avisos de cuotas de Winamax")
        return f"⚠️ Vigía: OddsPapi sin peticiones{gasto}. {mientras} {cuando}."

    def _sin_api(self, listos, fecha, pendientes):
        """Avisos de antes (cuotas minimas) para los partidos listos."""
        for jornada, p, clave in listos:
            try:
                self.evaluar(jornada, p, None, fecha)
            except Exception as e:  # un partido no tumba el ciclo
                log.exception("Error con %s", clave)
                self._log("error", clave, repr(e)[:300])
        return pendientes

    def _toca_leer(self, clave, ahora):
        """Si toca pedir otra vez las cuotas de este partido (cada
        API_CADA_MIN minutos, como mucho API_MAX_POR_PARTIDO veces)."""
        n, t = self._lecturas.get(clave, (0, None))
        if n >= API_MAX_POR_PARTIDO:
            self._espera(clave, f"ya se han pedido sus cuotas {n} veces")
            return False
        return t is None or (ahora - t).total_seconds() >= API_CADA_MIN * 60 - 5

    def _info_partido(self, j1, j2, d1, d2):
        """{jornada, n_partido, previos_j1, previos_j2, semanas_j1, semanas_j2}."""
        from vigia.frescura import info_partido
        dia = dia_jornada(self.reloj())
        hoy = md.jornadas_del_dia(dia)
        semana = {}
        for j in md.jornadas_hasta(dia):
            if j in self.datos.calendario:
                semana[j] = self.datos.calendario[j]
            else:
                if j not in self._semana:
                    self._semana[j] = md.partidos_de_jornada(self.datos.lineas(j))
                semana[j] = self._semana[j]
        info = info_partido(semana, hoy, j1, j2)
        return dict(info, semanas_j1=int(d1.get("semanas_historico") or 0),
                    semanas_j2=int(d2.get("semanas_historico") or 0))

    def evaluar_api(self, jornada, p, clave, fecha, partidos):
        """Partido listo: pide sus cuotas de Winamax a OddsPapi, guarda la
        primera lectura y avisa (una vez) si alguna llega a tu edge."""
        from modelo.motor import probabilidad
        from vigia import oddspapi
        from vigia.boton import DatosNoValidos, decodificar, preparar
        from vigia.mercados import texto_seleccion
        partido = clave
        db = {v["nombre_original"]: v for v in self.datos.jugadores.values()}
        n1, n2 = emparejar(p["j1"], list(db)), emparejar(p["j2"], list(db))
        if not n1 or not n2 or n1 == n2:
            falta = [c for c, n in ((p["j1"], n1), (p["j2"], n2)) if not n]
            return self._descartar(clave, partido,
                                   f"no esta en los datos: {', '.join(falta) or n1}")
        d1, d2 = db[n1], db[n2]   # J1 = primero del cartel
        if d1.get("PR", 0) <= 0 or d2.get("PR", 0) <= 0:
            return self._descartar(clave, partido, "sin Puntuacion Global")
        f = oddspapi.buscar_partido(partidos, n1, n2)
        if f is None:
            return self._espera(clave, "OddsPapi no tiene el partido")
        if f.get("statusId") not in (None, 0):
            # OddsPapi ya lo da en juego o terminado: con el plan gratuito no
            # hay cuotas en directo (pedirlas da 403)
            self._cerrados.add(clave)
            return self._espera(clave, "OddsPapi lo da ya empezado")
        if clave not in self._siguientes and not _pronto(f, self.reloj()):
            m = minutos_para_empezar(f, self.reloj())
            return self._espera(clave, f"faltan {m:.0f} min; sus cuotas se miran desde "
                                       f"{API_ANTES_MIN} min antes")
        if f.get("hasOdds") is False:
            return self._espera(clave, "Winamax aún no tiene cuotas (según OddsPapi)")
        if self.v3 is not None and not self._v3_tiene_previos(jornada, p, n1, n2, self.reloj()):
            m = minutos_para_empezar(f, self.reloj())
            if m is None or m > V3_ESPERA_HASTA_MIN:
                return self._espera(clave, "el modelo aún no tiene el último partido de algún "
                                           "jugador (se espera a que lo publique la web)")
            log.info("%s: empieza ya; se mira sin el último partido de algún jugador en el modelo", clave)
        n, _ = self._lecturas.get(clave, (0, None))
        self._lecturas[clave] = (n + 1, self.reloj())
        try:
            odds = self.api.cuotas(f["fixtureId"])
        except oddspapi.PartidoEnJuego:
            self._cerrados.add(clave)
            return self._espera(clave, "ya está en juego (OddsPapi no da cuotas en directo)")
        if odds.get("statusId", 0) != 0:
            self._cerrados.add(clave)
            return
        try:
            datos = decodificar(oddspapi.codificar(
                oddspapi.traducir(odds, f, self.reloj().timestamp(), self.api.casa)))
            r = preparar(datos, [n1, n2], [(n1, n2)])
        except (oddspapi.ErrorOddsPapi, DatosNoValidos) as e:
            return self._espera(clave, str(e))
        self._esperas.pop(clave, None)
        if self.v3 is not None:
            return self._evaluar_v3(jornada, p, clave, fecha, datos, r, d1, d2, n1, n2)

        req = reglas.requisito_volatilidad(d1.get("volatilidad"), d2.get("volatilidad"))
        edge_min = req["edge_min"] if req["ok"] else reglas.EDGE_MIN
        calc = calcular_partido(d1, d2, j1_saca_primero=True)
        alertas = self.hoja.alertas()
        banca = registro.banca_actual(alertas)
        apuestas = []
        for s in r["selecciones"]:
            prob = probabilidad(calc, s["sel"])
            if prob is None:
                continue
            ev = reglas.evaluar(reglas.MERCADO_DE_TIPO[s["sel"]["tipo"]], prob, s["cuota"],
                                edge_min, req["rebaja"], banca)
            if ev["importe"] > 0:
                apuestas.append({"texto": texto_seleccion(s["sel"], n1, n2),
                                 "cuota": s["cuota"], "p": prob, "ev": ev})
        apuestas.sort(key=lambda a: a["ev"]["edge"], reverse=True)

        avisar = req["ok"] and apuestas and not self._ya_avisado(clave, fecha)
        info = None
        if clave not in self._guardados or avisar:
            info = self._info_partido(n1, n2, d1, d2)
            self._guardar_lectura(datos, r, calc, banca, info, d1, d2, fecha)
            self._guardados.add(clave)
        if not avisar:
            if not req["ok"]:
                self._descartar(clave, partido, req["motivo"])
            return
        queda = registro.tope_del_dia(alertas) - registro.gastado_del_dia(alertas, fecha)
        hora = (datetime.fromtimestamp(datos["t"], MADRID).strftime("%H:%M")
                if datos["t"] else "")
        titulo, texto = aviso.componer(n1, n2, apuestas, edge_min, hora, queda=queda,
                                       vol=req["vol"], rebaja=req["rebaja"], info=info)
        from vigia.boton import enlace_web_winamax
        enlace = enlace_app(self.aj.app_url, n1, n2)
        self.notif.enviar(texto, urgente=True, enlace=enlace, titulo=titulo,
                          acciones=[("Abrir en la app", enlace),
                                    ("Winamax", enlace_web_winamax(datos["id"]))])
        self._avisados.add(clave)
        self._log("aviso", partido, f"{titulo} | {texto}".replace("\n", " | ")[:500])
        self.hoja.volcar_log()   # cuanto antes, para que el otro vigia lo vea
        log.info("AVISO %s\n%s", titulo, texto)

    def _evaluar_v3(self, jornada, p, clave, fecha, datos, r, d1, d2, n1, n2):
        """Reglas de dic 2026 con el modelo v3 (vigia/v3.py). Guarda la
        lectura como siempre (modelo viejo, para la app) y avisa una vez con
        todas las apuestas que cumplen alguna regla."""
        from vigia import v3 as v3mod
        from vigia.boton import enlace_web_winamax
        from vigia.mercados import texto_seleccion
        ahora = self.reloj()
        P = self.v3.probabilidades(n1, n2, ahora)
        regular = v3mod.es_regular(self.v3.serie_actual())
        ap = v3mod.apuestas(P, r["selecciones"], regular,
                            lambda sel: texto_seleccion(sel, n1, n2))
        if clave not in self._v3_anotados:
            self._v3_anotados.add(clave)
            decision = ", ".join(f"{a['regla']} {a['texto']} @{a['cuota']:.2f}" for a in ap) or "ninguna regla"
            self._log("v3", clave, (f"{v3mod.resumen(P, r['selecciones'])} · "
                                    f"{'semana normal' if regular else 'semana especial'} · {decision}")[:500])
        avisar = bool(ap) and not self._ya_avisado(clave, fecha)
        calc = calcular_partido(d1, d2, j1_saca_primero=True)
        alertas = self.hoja.alertas()
        banca = registro.banca_actual(alertas)
        info = None
        if clave not in self._guardados or avisar:
            info = self._info_partido(n1, n2, d1, d2)
            self._guardar_lectura(datos, r, calc, banca, info, d1, d2, fecha)
            self._guardados.add(clave)
        if not avisar:
            return
        queda = registro.tope_del_dia(alertas) - registro.gastado_del_dia(alertas, fecha)
        hora = (datetime.fromtimestamp(datos["t"], MADRID).strftime("%H:%M")
                if datos["t"] else "")
        titulo, texto = aviso.componer(n1, n2, ap, v3mod.FAV_EDGE_MIN, hora, queda=queda, info=info)
        # Lo mismo que el aviso, con todos los datos, para la pestana
        # 'recomendaciones' (importes recortados al tope como en el aviso)
        importes = ([a["ev"]["importe"] for a in ap] if queda is None else
                    aviso.repartir_tope([a["ev"]["importe"] for a in ap[:aviso.MAX_APUESTAS]], queda)
                    + [a["ev"]["importe"] for a in ap[aviso.MAX_APUESTAS:]])
        serie = ""
        try:
            serie = self.v3.serie_actual() or ""
        except Exception:
            pass
        base = {"fecha": fecha, "hora": ahora.strftime("%H:%M"),
                "inicio": (datetime.fromtimestamp(datos["t"], MADRID).strftime("%Y-%m-%d %H:%M")
                           if datos["t"] else ""),
                "jornada": jornada, "partido": f"{r['j1']} vs {r['j2']}", "j1": r["j1"],
                "j2": r["j2"], "match_id": datos["id"], "origen": "aviso",
                "semana": f"{'normal' if regular else 'especial'}" + (f" ({serie})" if serie else ""),
                "id_base": f"{fecha}-{datos['id']}"}
        recs = v3mod.filas_recomendacion(ap, importes, P, r["selecciones"], base)
        # Doble con otro FAVORITO de hoy que aun no haya empezado
        fav = next((a for a in ap if a["regla"] == "FAVORITO"), None)
        if fav:
            rec = next(f for f, a in zip(recs, ap) if a is fav)
            fav = dict(fav, texto_corto=texto_seleccion(fav["sel"], n1, n2), t=datos["t"] or 0,
                       id=rec["id"], partido=rec["partido"], inicio=rec["inicio"])
            otro = next((f for c, f in self._favoritos.items()
                         if c != clave and c not in self._cerrados
                         and c not in self._combi_usados
                         and (f["t"] or 0) > ahora.timestamp() - 60), None)
            if otro and clave not in self._combi_usados:
                linea, _ = v3mod.linea_doble(otro, fav)
                texto += "\n" + linea
                recs.append(v3mod.fila_doble(otro, fav, base))
            self._favoritos[clave] = fav
        self._guardar_recomendaciones(recs)
        enlace = enlace_app(self.aj.app_url, n1, n2)
        self.notif.enviar(texto, urgente=True, enlace=enlace, titulo=titulo,
                          acciones=[("Abrir en la app", enlace)] + _botones_winamax(datos["id"], ap))
        self._avisados.add(clave)
        self._log("aviso", clave, f"{titulo} | {texto}".replace("\n", " | ")[:500])
        self.hoja.volcar_log()
        log.info("AVISO %s\n%s", titulo, texto)

    # ── combinadas de favoritos con tiempo ─────────────────────────────
    def _combinadas(self, ahora, fecha):
        """Cada COMBI_CADA_MIN minutos: lee (una vez) las cuotas de los
        partidos de hoy que aun tienen tiempo, apunta los FAVORITO y avisa
        de las dobles / triples que se pueden hacer ya (vigia/v3.py)."""
        from vigia import oddspapi, v3 as v3mod
        if not self.api or (self._api_parada and ahora < self._api_parada):
            return
        if self._combi_t and (ahora - self._combi_t).total_seconds() < v3mod.COMBI_CADA_MIN * 60 - 5:
            return
        self._combi_t = ahora
        candidatos = []
        for jornada, lista in self.datos.calendario.items():
            for p in lista:
                clave = self._partido(jornada, p)
                if (p["estado"] == "pendiente" and clave not in self._combi_usados
                        and clave not in self._cerrados):
                    candidatos.append((jornada, p, clave))
        if not candidatos:
            return
        por_leer = [c for c in candidatos if c[2] not in self._combi_patas]
        try:
            if por_leer and (self._lista is None
                             or (ahora - self._lista_t).total_seconds() >= v3mod.COMBI_LISTA_MIN * 60):
                self._lista, self._lista_t = self.api.partidos(ahora), ahora
        except oddspapi.ErrorOddsPapi as e:
            log.warning("OddsPapi (combinadas): %s", e)
            if e.definitivo:
                self._parar_api(e, ahora, [], fecha, 0)
            return
        quedan = False
        for jornada, p, clave in por_leer:
            try:
                pata = self._favorito_con_tiempo(jornada, p, clave, ahora)
            except oddspapi.ErrorOddsPapi as e:
                if e.definitivo:
                    self._parar_api(e, ahora, [], fecha, 0)
                    return
                pata = None
            if pata is None:     # aun no se puede saber (sin cuotas, sin tiempo...)
                quedan = quedan or self._combi_lecturas.get(clave, 0) < v3mod.COMBI_MAX_LECTURAS
                continue
            self._combi_patas[clave] = pata
        limite = ahora.timestamp() + v3mod.COMBI_MIN_ANTES * 60
        patas = [x for c, x in self._combi_patas.items()
                 if x and c not in self._combi_usados and x["t"] >= limite]
        for grupo in v3mod.agrupar_combinadas(patas, ahora.timestamp(), quedan):
            self._avisar_combinada(grupo, ahora, fecha)

    def _favorito_con_tiempo(self, jornada, p, clave, ahora):
        """Lee las cuotas de un partido que aun no empieza (como mucho
        COMBI_MAX_LECTURAS veces) y devuelve su pata FAVORITO, False si no
        cumple la regla, o None si aun no se sabe."""
        from vigia import oddspapi, v3 as v3mod
        from vigia.boton import DatosNoValidos, decodificar, preparar
        from vigia.mercados import texto_seleccion
        from vigia.reglas import cuota_minima
        db = {v["nombre_original"]: v for v in self.datos.jugadores.values()}
        n1, n2 = emparejar(p["j1"], list(db)), emparejar(p["j2"], list(db))
        if not n1 or not n2 or n1 == n2:
            return False
        f = oddspapi.buscar_partido(self._lista or [], n1, n2)
        if f is None or f.get("hasOdds") is False:
            return None
        if f.get("statusId") not in (None, 0):
            return False
        m = minutos_para_empezar(f, ahora)
        if m is None or m < v3mod.COMBI_MIN_ANTES:
            return False
        if not self._al_dia_para_combinada(jornada, p, n1, n2, ahora):
            return None          # aun juegan antes: se lee cuando el modelo tenga esos partidos
        n = self._combi_lecturas.get(clave, 0)
        if n >= v3mod.COMBI_MAX_LECTURAS:
            return False
        self._combi_lecturas[clave] = n + 1
        try:
            odds = self.api.cuotas(f["fixtureId"])
        except oddspapi.PartidoEnJuego:
            return False
        if odds.get("statusId", 0) != 0:
            return False
        try:
            datos = decodificar(oddspapi.codificar(
                oddspapi.traducir(odds, f, ahora.timestamp(), self.api.casa)))
            r = preparar(datos, [n1, n2], [(n1, n2)])
        except (oddspapi.ErrorOddsPapi, DatosNoValidos):
            return None
        P = self.v3.probabilidades(n1, n2, ahora)
        fav = next((a for a in v3mod.apuestas(P, r["selecciones"], True,
                                                lambda sel: texto_seleccion(sel, n1, n2))
                    if a["regla"] == "FAVORITO"), None)
        if fav is None:
            return False
        t = datos["t"] or (ahora.timestamp() + m * 60)
        inicio = datetime.fromtimestamp(t, MADRID)
        base = {"fecha": fecha_jornada(ahora), "hora": ahora.strftime("%H:%M"),
                "inicio": inicio.strftime("%Y-%m-%d %H:%M"), "jornada": jornada,
                "partido": f"{r['j1']} vs {r['j2']}", "j1": r["j1"], "j2": r["j2"],
                "match_id": datos["id"], "origen": "combinada", "semana": "",
                "id_base": f"{fecha_jornada(ahora)}-{datos['id']}-C"}
        fila = v3mod.filas_recomendacion([fav], [0], P, r["selecciones"], base)[0]
        fila["regla"] = registro.REGLA_PATA
        return {"clave": clave, "t": t, "hora": inicio.strftime("%H:%M"), "fila": fila,
                "match_id": datos["id"], "wm": fav.get("wm", ""),
                "id": fila["id"], "partido": fila["partido"], "inicio": fila["inicio"],
                "cuota": fav["cuota"], "p": fav["p"],
                "cuota_min": cuota_minima(fav["p"], v3mod.FAV_EDGE_MIN) or fav["cuota"],
                "texto_corto": texto_seleccion(fav["sel"], n1, n2),
                "partido_corto": f"{aviso.nombre_corto(n1)}–{aviso.nombre_corto(n2)}"}

    def _al_dia_para_combinada(self, jornada, p, n1, n2, ahora):
        """Una pata solo entra en una combinada cuando sus dos jugadores ya
        han jugado sus partidos previos de hoy (terminados en la hoja de la
        jornada) y el modelo v3 los tiene en su historial. Con el modelo de
        por la manana la ventaja del favorito casi desaparece (vigia/v3.py)."""
        from vigia.frescura import partido_anterior
        lista = self.datos.calendario.get(jornada) or []
        fr = partido_anterior(lista, p["j1"], p["j2"], self.datos.stats_jornada(jornada))
        if not all(r["ok"] for r in fr):
            return False
        return self._v3_tiene_previos(jornada, p, n1, n2, ahora, fr)

    def _v3_tiene_previos(self, jornada, p, n1, n2, ahora, fr=None):
        """¿Tiene el modelo v3 los partidos de hoy que los dos jugadores ya
        han terminado en la hoja de la jornada? Los saca de la web de la
        Modus cada 4 min: si le falta alguno, se los pide al momento (como
        mucho una vez por minuto) y lo vuelve a mirar."""
        from vigia.frescura import partido_anterior
        jugados = getattr(self.v3, "jugados_hoy", None)
        if jugados is None:
            return True
        if fr is None:
            fr = partido_anterior(self.datos.calendario.get(jornada) or [], p["j1"], p["j2"],
                                  self.datos.stats_jornada(jornada))

        def completo():
            return all(jugados(n, ahora) >= r["jugados"] for n, r in zip((n1, n2), fr))
        if completo():
            return True
        if self._v3_forzado is not None and (ahora - self._v3_forzado).total_seconds() < 55:
            return False
        self._v3_forzado = ahora
        try:
            ya = getattr(self.v3, "ponerse_al_dia_ya", None)
            ya(ahora) if ya else self.v3.ponerse_al_dia(ahora, forzar=True)
        except Exception:
            log.exception("v3: error bajando partidos nuevos")
        return completo()

    def _avisar_combinada(self, patas, ahora, fecha):
        """Manda el aviso de una combinada y la apunta en 'recomendaciones'
        (cada pata como PATA con importe 0 y la combinada con sus ids)."""
        from vigia import v3 as v3mod
        # otro vigia (portatil o GitHub) puede haber usado ya alguna pata
        usados = {c for d in self.hoja.log_del_dia(fecha) if d.get("tipo") == "combinada"
                  for c in str(d.get("partido", "")).split(" | ") if c}
        self._combi_usados |= usados
        if any(p["clave"] in usados for p in patas):
            return
        titulo, texto, _, _ = v3mod.texto_combinada(patas)
        enlace = f"{self.aj.app_url}/?seccion=recomendadas"
        # Un boton por pata: cada uno abre su partido en la app de Winamax con
        # la apuesta ya en el boleto (o, sin ids, la web del partido). Tocar el
        # aviso abre la app de Modus.
        from vigia.boton import enlace_boleto_app, enlace_web_winamax
        patas_wm = [(p["texto_corto"], enlace_boleto_app(p.get("match_id"), p.get("wm"))
                     or enlace_web_winamax(p.get("match_id"))) for p in patas]
        acciones = patas_wm if len(patas_wm) >= 3 else [("Ver en la app", enlace)] + patas_wm
        self.notif.enviar(texto, urgente=True, enlace=enlace, titulo=titulo, acciones=acciones)
        claves = [p["clave"] for p in patas]
        self._combi_usados.update(claves)
        self._log("combinada", " | ".join(claves), f"{titulo} | {texto}".replace("\n", " | ")[:500])
        self.hoja.volcar_log()
        base = {"fecha": fecha, "hora": ahora.strftime("%H:%M"), "origen": "combinada",
                "jornada": patas[0]["fila"].get("jornada", ""), "semana": ""}
        self._guardar_recomendaciones([p["fila"] for p in patas]
                                      + [v3mod.fila_combinada(patas, base)])
        log.info("COMBINADA %s\n%s", titulo, texto)

    # ── regla de prueba MOVIMIENTO (seguir el dinero) ──────────────────
    def _movimientos(self, ahora, fecha):
        """Cada MOV_CADA_MIN minutos: los partidos de hoy que empiezan dentro
        de 40-90 min se miran UNA vez con el historial de cuotas de OddsPapi
        (1 peticion): si la cuota de ganador o handicap +-1,5 (1,40-2,50) ha
        bajado desde la apertura, aviso de 2,5 EUR."""
        from vigia import oddspapi, v3 as v3mod
        if (not self.api or not hasattr(self.api, "historico")
                or (self._api_parada and ahora < self._api_parada)):
            return
        if self._mov_t and (ahora - self._mov_t).total_seconds() < v3mod.MOV_CADA_MIN * 60 - 5:
            return
        self._mov_t = ahora
        lista = None
        for jornada, partidos in self.datos.calendario.items():
            for p in partidos:
                clave = self._partido(jornada, p)
                if p["estado"] != "pendiente" or clave in self._mov_hechos or clave in self._cerrados:
                    continue
                if lista is None:
                    if self._lista is None or (ahora - self._lista_t).total_seconds() >= 3600:
                        try:
                            self._lista, self._lista_t = self.api.partidos(ahora), ahora
                        except oddspapi.ErrorOddsPapi as e:
                            log.warning("OddsPapi (movimiento): %s", e)
                            return
                    lista = self._lista or []
                try:
                    self._movimiento(jornada, p, clave, ahora, fecha, lista)
                except oddspapi.ErrorOddsPapi as e:
                    self._mov_hechos.add(clave)
                    log.warning("OddsPapi (movimiento, %s): %s", clave, e)
                    if e.definitivo:
                        # p. ej. el plan no deja leer el historial: se apaga la
                        # regla hasta que el vigia arranque otra vez (sin tocar
                        # los avisos normales)
                        self._mov_t = ahora + timedelta(hours=12)
                        self._log("error", "movimiento", f"regla apagada: {e}"[:300])
                        return

    def _movimiento(self, jornada, p, clave, ahora, fecha, lista):
        """Un partido de la regla MOVIMIENTO (ver _movimientos)."""
        from vigia import oddspapi, v3 as v3mod
        from vigia.boton import DatosNoValidos, decodificar, preparar
        from vigia.mercados import texto_seleccion
        db = {v["nombre_original"]: v for v in self.datos.jugadores.values()}
        n1, n2 = emparejar(p["j1"], list(db)), emparejar(p["j2"], list(db))
        if not n1 or not n2 or n1 == n2:
            self._mov_hechos.add(clave)
            return
        f = oddspapi.buscar_partido(lista, n1, n2)
        if f is None or f.get("hasOdds") is False:
            return
        if f.get("statusId") not in (None, 0):
            self._mov_hechos.add(clave)
            return
        m = minutos_para_empezar(f, ahora)
        if m is None or m < v3mod.MOV_ANTES_MIN[0]:
            self._mov_hechos.add(clave)     # ya no da tiempo
            return
        if m > v3mod.MOV_ANTES_MIN[1]:
            return                          # aun es pronto: se mira mas tarde
        self._mov_hechos.add(clave)
        hist = self.api.historico(f["fixtureId"])
        odds_ahora, primera = oddspapi.de_historico(hist, "ultima", self.api.casa)
        odds_apertura, _ = oddspapi.de_historico(hist, "apertura", self.api.casa)
        try:
            abierta = datetime.fromisoformat(primera.replace("Z", "+00:00"))
        except ValueError:
            return
        if (ahora - abierta).total_seconds() < v3mod.MOV_ABIERTA_MIN * 60:
            return
        try:
            datos = decodificar(oddspapi.codificar(
                oddspapi.traducir(odds_ahora, f, ahora.timestamp(), self.api.casa)))
            datos0 = decodificar(oddspapi.codificar(
                oddspapi.traducir(odds_apertura, f, ahora.timestamp(), self.api.casa)))
            r = preparar(datos, [n1, n2], [(n1, n2)])
            r0 = preparar(datos0, [n1, n2], [(n1, n2)])
        except (oddspapi.ErrorOddsPapi, DatosNoValidos):
            return
        P = self.v3.probabilidades(n1, n2, ahora)
        ap = v3mod.apuestas_movimiento(r["selecciones"], r0["selecciones"], P,
                                       lambda sel: texto_seleccion(sel, n1, n2))
        if not ap:
            return
        inicio = datetime.fromtimestamp(datos["t"], MADRID) if datos["t"] else None
        titulo, texto = v3mod.texto_movimiento(n1, n2, inicio.strftime("%H:%M") if inicio else "", ap)
        enlace = enlace_app(self.aj.app_url, n1, n2)
        self.notif.enviar(texto, urgente=True, enlace=enlace, titulo=titulo,
                          acciones=[("Abrir en la app", enlace)] + _botones_winamax(datos["id"], ap))
        self._log("movimiento", clave, f"{titulo} | {texto}".replace("\n", " | ")[:500])
        self.hoja.volcar_log()
        serie = ""
        try:
            serie = self.v3.serie_actual() or ""
        except Exception:
            pass
        regular = v3mod.es_regular(serie)
        base = {"fecha": fecha, "hora": ahora.strftime("%H:%M"),
                "inicio": inicio.strftime("%Y-%m-%d %H:%M") if inicio else "",
                "jornada": jornada, "partido": f"{r['j1']} vs {r['j2']}", "j1": r["j1"],
                "j2": r["j2"], "match_id": datos["id"], "origen": "aviso",
                "semana": f"{'normal' if regular else 'especial'}" + (f" ({serie})" if serie else ""),
                "id_base": f"{fecha}-{datos['id']}-M"}
        filas = v3mod.filas_recomendacion(ap, [a["ev"]["importe"] for a in ap], P,
                                          r["selecciones"], base)
        for fila, a in zip(filas, ap):
            fila.update(cuota_min="", cuota_apertura=a["cuota_apertura"])
        self._guardar_recomendaciones(filas)
        log.info("MOVIMIENTO %s\n%s", titulo, texto)

    def _guardar_recomendaciones(self, filas):
        """Apunta en 'recomendaciones' las apuestas de un aviso (si la hoja
        la tiene; un fallo aqui no impide el aviso)."""
        anadir = getattr(self.hoja, "anadir_recomendaciones", None)
        if not filas or anadir is None:
            return
        try:
            anadir(filas)
        except Exception as e:
            log.exception("No se pudieron guardar las recomendaciones")
            self._log("error", filas[0].get("partido", ""), f"recomendaciones: {e!r}"[:300])

    def _reconstruir_recomendaciones(self):
        """Una vez por arranque: si la pestana 'recomendaciones' esta vacia,
        la llena con lo que el vigia recomendo antes de existir (desde el 8
        de diciembre, sacado de sus lecturas en cuotas_winamax)."""
        if self._recom_revisadas:
            return
        self._recom_revisadas = True
        leer = getattr(self.hoja, "recomendaciones", None)
        if leer is None or leer():
            return
        from vigia import v3 as v3mod
        filas = v3mod.reconstruir_recomendaciones(self.hoja.filas_winamax(), self.v3)
        if filas:
            self.hoja.anadir_recomendaciones(filas)
            self._log("recomendaciones", "", f"{len(filas)} reconstruidas desde el "
                                             f"{v3mod.DESDE_V3[0]} {v3mod.DESDE_V3[1]}")

    def _guardar_lectura(self, datos, r, calc, banca, info, d1, d2, fecha):
        """Guarda la lectura en cuotas_winamax (solo partidos fiables, como
        la app), con fuente 'vigia'."""
        if not registro.fiable(info):
            return
        ahora = self.reloj()
        base = dict(info, fecha=fecha, hora=ahora.strftime("%H:%M"), lectura=datos["h"],
                    match_id=datos["id"], j1=r["j1"], j2=r["j2"],
                    inicio=(datetime.fromtimestamp(datos["t"], MADRID)
                            .strftime("%Y-%m-%d %H:%M") if datos["t"] else ""),
                    vol_j1=_vol_num(d1.get("volatilidad")),
                    vol_j2=_vol_num(d2.get("volatilidad")), fuente="vigia", resultado="")
        filas = registro.filas_de_lectura(base, r["selecciones"], r["sin_asignar"], calc, banca)
        if filas:
            self.hoja.anadir_winamax(filas)

    # ── resultados de las apuestas apuntadas en la app ───────────────────
    def _partido_real(self, f, cache):
        """(partido terminado de la hoja, jornada, invertido) de la fila f,
        o None. invertido: J1 de la fila es J2 en la hoja."""
        try:
            dia = datetime.fromisoformat(f["fecha"])
        except (KeyError, ValueError, TypeError):
            return None
        jornadas = [f.get("jornada")] if f.get("jornada") else md.jornadas_del_dia(dia)
        for j in jornadas:
            if j not in cache:
                cache[j] = md.partidos_de_jornada(self.datos.lineas(j))
            for cp in cache[j]:
                if cp["estado"] != "terminado":
                    continue
                if mismo_jugador(cp["j1"], f["j1"]) and mismo_jugador(cp["j2"], f["j2"]):
                    return cp, j, False
                if mismo_jugador(cp["j1"], f["j2"]) and mismo_jugador(cp["j2"], f["j1"]):
                    return cp, j, True
        return None

    def _resultado_real(self, f, cache):
        """(legs1, legs2, 180s_1, 180s_2) del partido de la fila f, con J1/J2
        en el orden de la fila, si ya ha terminado; si no, None."""
        r = self._partido_real(f, cache)
        if not r:
            return None
        cp, _, inv = r
        if inv:
            return (cp["legs2"], cp["legs1"], cp["t180_2"], cp["t180_1"])
        return (cp["legs1"], cp["legs2"], cp["t180_1"], cp["t180_2"])

    def _pendientes(self, filas, hoy, campos=("n_partido",)):
        """Filas sin resultado, o a las que les falta alguno de `campos` y son
        de esta semana (la hoja de cada jornada se reescribe la siguiente)."""
        hace_6 = (hoy - timedelta(days=6)).isoformat()
        return [f for f in filas
                if f.get("resultado") not in ("ganada", "perdida")
                or (any(str(f.get(c, "")).strip() == "" for c in campos)
                    and str(f.get("fecha", "")) >= hace_6)]

    def _previos(self, f, jornada, orden, cache):
        """Partidos de cada jugador en la semana antes de este (para saber si
        el partido es fiable): {previos_j1, previos_j2}."""
        from vigia.frescura import partidos_previos
        dia = datetime.fromisoformat(f["fecha"])
        semana = {}
        for j in md.jornadas_hasta(dia):
            if j not in cache:
                cache[j] = md.partidos_de_jornada(self.datos.lineas(j))
            semana[j] = cache[j]
        return {"previos_j1": partidos_previos(semana, f["j1"], jornada, orden),
                "previos_j2": partidos_previos(semana, f["j2"], jornada, orden)}

    def _liquidar_recomendaciones(self, cache, hoy):
        """Resultado, marcador y beneficio de las recomendaciones de los
        ultimos 7 dias cuyos partidos han terminado; las dobles, cuando
        estan sus dos apuestas."""
        leer = getattr(self.hoja, "recomendaciones", None)
        if leer is None:
            return 0
        filas = leer()
        hace_7 = (hoy - timedelta(days=7)).isoformat()
        por_id = {f.get("id"): f for f in filas}
        cambios, n = [], 0
        for f in filas:
            if (f.get("resultado") in ("ganada", "perdida") or f.get("regla") in registro.COMBINADAS
                    or not f.get("seleccion_json") or str(f.get("fecha", "")) < hace_7):
                continue
            r = self._partido_real(f, cache)
            if not r:
                continue
            cp, jornada, _ = r
            real = self._resultado_real(f, cache)
            ok = reglas.acierta(registro.seleccion(f), *real)
            if ok is None:
                continue
            res = "ganada" if ok else "perdida"
            campos = {"resultado": res,
                      "marcador": f"{real[0]}-{real[1]} · 180s {real[2]}-{real[3]}",
                      "beneficio": round(registro.beneficio_recomendacion(dict(f, resultado=res)), 2)}
            if not str(f.get("n_partido", "")).strip():
                campos.update(jornada=f.get("jornada") or jornada, n_partido=cp["orden"] + 1)
            f.update(campos)
            cambios.append((f["_fila"], campos))
            n += 1
        for f in filas:
            if f.get("regla") not in registro.COMBINADAS or f.get("resultado") in ("ganada", "perdida"):
                continue
            res = registro.resultado_doble(f, por_id)
            if res:
                campos = {"resultado": res,
                          "beneficio": round(registro.beneficio_recomendacion(dict(f, resultado=res)), 2)}
                cambios.append((f["_fila"], campos))
                n += 1
        if cambios:
            self.hoja.actualizar_recomendaciones(cambios)
        return n

    def liquidar(self):
        """Apunta el resultado de las apuestas (pestana alertas: resultado y
        beneficio) y de las cuotas guardadas con el boton (cuotas_winamax)
        cuyos partidos ya han terminado. De paso rellena la jornada y el
        numero de partido de las filas que no lo tienen."""
        cache = {}
        hoy = (self.reloj() or ahora_madrid()).date()
        n = 0
        filas = [f for f in self.hoja.alertas()
                 if f.get("tipo_aviso") in (registro.AVISO_APUESTA, registro.AVISO_REVISAR)]
        for f in self._pendientes(filas, hoy):
            r = self._partido_real(f, cache)
            if not r:
                continue
            cp, jornada, _ = r
            campos = {} if f.get("n_partido") else {"jornada": f.get("jornada") or jornada,
                                                     "n_partido": cp["orden"] + 1}
            ok = None
            if f.get("resultado") not in ("ganada", "perdida"):
                real = self._resultado_real(f, cache)
                ok = reglas.acierta(registro.seleccion(f), *real)
            if ok is not None:
                resultado = "ganada" if ok else "perdida"
                # Las apostadas, con lo que de verdad apostaste (importe_real)
                ben = registro.beneficio_fila(dict(f, resultado=resultado),
                                              real=f.get("estado") == registro.ESTADO_APOSTADA)
                campos.update(resultado=resultado, beneficio=round(ben, 2))
                self._log("resultado", f.get("partido", ""),
                          f"{resultado} ({cp['legs1']}-{cp['legs2']}, "
                          f"180s {cp['t180_1']}-{cp['t180_2']})")
                n += 1
            if campos:
                self.hoja.actualizar_alerta(f["_fila"], campos)

        try:
            n += self._liquidar_recomendaciones(cache, hoy)
        except Exception:
            log.exception("Error apuntando resultados de recomendaciones")

        # Cuotas de Winamax guardadas con el boton: todas en una peticion
        cambios, n_wm = [], 0
        for f in self._pendientes(self.hoja.filas_winamax(), hoy,
                                  ("n_partido", "previos_j1", "previos_j2")):
            r = self._partido_real(f, cache)
            if not r:
                continue
            cp, jornada, _ = r
            campos = {} if f.get("n_partido") else {"jornada": f.get("jornada") or jornada,
                                                     "n_partido": cp["orden"] + 1}
            if str(f.get("previos_j1", "")).strip() == "":
                campos.update(self._previos(f, f.get("jornada") or jornada, cp["orden"], cache))
            if f.get("resultado") not in ("ganada", "perdida") and f.get("seleccion_json"):
                ok = reglas.acierta(registro.seleccion(f), *self._resultado_real(f, cache))
                if ok is not None:
                    campos["resultado"] = "ganada" if ok else "perdida"
                    n_wm += 1
            if campos:
                cambios.append((f["_fila"], campos))
        if cambios:
            self.hoja.actualizar_winamax(cambios)
            if n_wm:
                self._log("resultado", "", f"{n_wm} cuotas de Winamax con resultado")
        return n + n_wm
