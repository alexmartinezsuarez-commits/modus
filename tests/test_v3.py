"""Modelo v3 y reglas de aviso de diciembre de 2026 (vigia/v3.py)."""

import copy
import csv
import math
from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from modelo import v3 as mv
from vigia import v3
from vigia.hoja import HojaMemoria
from vigia.nucleo import Vigia
from tests.test_vigia_api import AJ, Api, Datos, J, Notif, ODDS, RELOJ, M

PAGINA = (
    '<main><div class="meta-right"> <a href="#" class="tab">23 Oct 2026 / 15:47</a> '
    '<a href="#" class="tab">Series 15</a> <a href="#" class="tab">Group C</a> </div>'
    '<div class="mobile-tabs"> <a class="tab">Group C</a> <a class="tab">Series 15</a> '
    '<a class="tab">Week 12</a> </div><div class="vs-row"> '
    '<div class="player-name player-one "> David O <em>Hara</em> </div> '
    '<div class="score-area"> <span class="">{l1}</span> <span class="highlight">{l2}</span> </div> '
    '<div class="player-name player-two highlight"> Ricardo <em>Ulrich</em> </div> </div>'
    '<div class="stat-row"> <div class="stat-left ">75<small>.93</small></div> '
    '<div class="stat-label">Average</div> <div class="stat-right highlight">84<small>.67</small></div> </div>'
    '<div class="stat-row"> <div class="stat-left ">0</div> <div class="stat-label">180s</div> '
    '<div class="stat-right highlight">1</div> </div>'
    '<div class="stat-row"> <div class="stat-left ">3/3</div> <div class="stat-label">Checkouts</div> '
    '<div class="stat-right highlight">4/7</div> </div></main>')


def test_lee_la_pagina_de_un_partido():
    f = v3.leer_partido(PAGINA.format(l1=3, l2=4), 21000)
    assert f["fecha"] == "2026-10-23" and f["hora"] == "15:47" and f["serie"] == "Series 15"
    assert f["semana"] == "Week 12" and f["p1"] == "David O Hara" and f["p2"] == "Ricardo Ulrich"
    assert (f["l1"], f["l2"], f["a1"], f["a2"]) == ("3", "4", "75.93", "84.67")
    assert (f["t180_1"], f["t180_2"], f["coh2"], f["coa2"]) == ("0", "1", "4", "7")
    assert v3.leer_partido("<main>Match Not Found</main>", 1) is None


def test_terminado_y_semana_regular():
    ahora = datetime(2026, 10, 23, 16, 0)
    assert v3.terminado({"l1": "4", "l2": "2"}, ahora)
    assert not v3.terminado({"l1": "2", "l2": "1", "fecha": "2026-10-23", "hora": "15:50"}, ahora)
    assert not v3.terminado({"l1": "3", "l2": "1", "fecha": "2026-10-23", "hora": "15:50"}, ahora)
    assert v3.terminado({"l1": "3", "l2": "1", "fecha": "2026-10-23", "hora": "15:00"}, ahora)
    assert v3.es_regular("Series 15") and not v3.es_regular("Rising Stars 2")
    assert not v3.es_regular("Women's Week 6") and not v3.es_regular("")
    html = ('<select id="seriesSelect"> <option value="26" > Series 15 </option> '
            '<option value="32" selected > Rising Stars 2 </option> </select>')
    assert v3.serie_de_la_web(html) == "Rising Stars 2"


def _csv(ruta, n=200):
    """Historial sintetico: 'Fuerte' (media 95) gana casi siempre a los demas."""
    t = datetime(2026, 9, 1, 12, 0)
    with open(ruta, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=mv.CABECERA)
        w.writeheader()
        for i in range(n):
            rival = f"Rival {i % 7}"
            fuerte_gana = i % 6 != 0
            w.writerow({"id": 1000 + i, "fecha": t.date().isoformat(), "hora": t.strftime("%H:%M"),
                        "serie": "Series 15", "p1": "Fuerte Uno", "p2": rival,
                        "l1": 4 if fuerte_gana else 2, "l2": 1 if fuerte_gana else 4,
                        "a1": 95.0, "a2": 82.0, "t180_1": 2, "t180_2": 0})
            t += timedelta(hours=2)


def test_motor_aprende_del_historial_y_se_pone_al_dia(tmp_path):
    _csv(tmp_path / "modus_partidos.csv")
    paginas = {
        v3.URL_RESULTADOS: ('<select id="seriesSelect"><option value="26" selected> Series 15 </option>'
                            '</select><select id="weekSelect"><option value="200" selected> Week 3 </option>'
                            '</select><a onclick="location.href=\'match-db-stats.php?match_id=1300\'">'),
        v3.URL_PARTIDO.format(1300): PAGINA.format(l1=4, l2=0),
    }

    def bajar(url):
        if url in paginas:
            return paginas[url]
        if url.startswith(v3.URL_RESULTADOS):
            return "<main></main>"
        return "<main>Match Not Found</main>"

    motor = v3.MotorV3(tmp_path, bajar=bajar, pausa=0)
    assert motor.n_partidos == 200 and motor.theta[1] > 0
    P = motor.probabilidades("Fuerte Uno", "Rival 3", datetime(2026, 10, 20, tzinfo=M))
    assert P["p1"] > 0.75
    nuevos = motor.ponerse_al_dia(datetime(2026, 10, 23, 18, 0, tzinfo=M), forzar=True)
    assert nuevos == 1 and 1300 in motor.filas and motor.n_partidos == 201
    assert "Ricardo Ulrich" in (tmp_path / "modus_partidos.csv").read_text(encoding="utf-8")
    assert motor.serie_actual() == "Series 15"


def _P(p_leg, r180=(0.2, 0.2)):
    r = {"d": 0.0, "delo": 0.0, "nivel1": 90.0, "nivel2": 85.0, "r180_1": r180[0], "r180_2": r180[1],
         "n1": 10, "n2": 10}
    th = (math.log(p_leg / (1 - p_leg)), 0, 0)
    return mv.probabilidades(th, r)


def _sel(tipo, cuota, **k):
    return {"sel": dict(tipo=tipo, **k), "cuota": cuota}


def _texto(sel):
    return f"{sel['tipo']} {sel.get('jugador', sel.get('quien', sel.get('lado', '')))}"


def test_regla_favorito_solo_con_cuota_baja_y_el_modelo_de_acuerdo():
    P = _P(0.70)                       # P(J1 gana el partido) ~ 0,93
    p1 = P["p1"]
    sel = [_sel("ganador", 1.30, jugador=1), _sel("ganador", 3.40, jugador=2)]
    ap = v3.apuestas(P, sel, regular=False, texto=_texto)
    assert [a["regla"] for a in ap] == ["FAVORITO"] and ap[0]["ev"]["importe"] == 5.0
    assert abs(ap[0]["ev"]["edge"] - (p1 * 1.30 - 1)) < 1e-9
    # cuota por encima de 1,40: no
    assert v3.apuestas(P, [_sel("ganador", 1.45, jugador=1)], False, _texto) == []
    # ni por debajo de 1,10 (5 EUR para ganar 0,35 no compensa)
    assert v3.apuestas(P, [_sel("ganador", 1.07, jugador=1)], False, _texto) == []
    assert [a["regla"] for a in v3.apuestas(P, [_sel("ganador", 1.10, jugador=1)], False, _texto)] \
        == ["FAVORITO"]
    # el modelo claramente en contra (edge < -5 %): no
    P2 = _P(0.60)                      # P(J1) ~ 0,71 -> 0,71*1,30-1 = -8 %
    assert v3.apuestas(P2, [_sel("ganador", 1.30, jugador=1), _sel("ganador", 3.4, jugador=2)],
                       False, _texto) == []


def test_reglas_en_prueba_solo_en_semanas_normales():
    P = _P(0.5, r180=(0.20, 0.20))
    sel = [_sel("ganador", 2.40, jugador=1), _sel("ganador", 1.70, jugador=2)]
    # p(J1)=0,5; justa de Winamax ~0,41; mezcla ~0,455 -> edge 0,455*2,4-1 = +9 %: no llega al 10 %
    assert v3.apuestas(P, sel, True, _texto) == []
    sel = [_sel("ganador", 2.60, jugador=1), _sel("ganador", 1.62, jugador=2)]
    ap = v3.apuestas(P, sel, True, _texto)
    assert [a["regla"] for a in ap] == ["NO_FAV"] and ap[0]["ev"]["importe"] == 2.5
    assert v3.apuestas(P, sel, False, _texto) == []          # semana especial: no
    # Mas 180s: edge del modelo entre 0 y 10 % y cuota 2,5-3,5
    m1 = P["mas180"][0]
    c = round(1.05 / m1, 2)
    assert 2.5 <= c <= 3.5
    ap = v3.apuestas(P, [_sel("mas_180", c, quien=1)], True, _texto)
    assert [a["regla"] for a in ap] == ["MAS180"]
    assert v3.apuestas(P, [_sel("mas_180", c, quien=0)], True, _texto) == []   # el empate no
    # Handicap -1,5 con cuota >= 1,70
    Ph = _P(0.62)
    ph = mv.prob_seleccion(Ph, {"tipo": "handicap", "jugador": 1, "linea": -1.5})
    ap = v3.apuestas(Ph, [_sel("handicap", round(1.0 / ph, 2), jugador=1, linea=-1.5)], True, _texto)
    assert [a["regla"] for a in ap] == ["HCAP"]


def test_probabilidades_v3_cuadran():
    P = _P(0.6)
    g1 = mv.prob_seleccion(P, {"tipo": "ganador", "jugador": 1})
    assert abs(g1 + mv.prob_seleccion(P, {"tipo": "ganador", "jugador": 2}) - 1) < 1e-9
    h = mv.prob_seleccion(P, {"tipo": "handicap", "jugador": 1, "linea": -1.5})
    h2 = mv.prob_seleccion(P, {"tipo": "handicap", "jugador": 2, "linea": 1.5})
    assert abs(h + h2 - 1) < 1e-9 and h < g1
    ov = mv.prob_seleccion(P, {"tipo": "total_legs", "lado": "mas", "linea": 5.5})
    un = mv.prob_seleccion(P, {"tipo": "total_legs", "lado": "menos", "linea": 5.5})
    assert abs(ov + un - 1) < 1e-9
    m = [mv.prob_seleccion(P, {"tipo": "mas_180", "quien": q}) for q in (1, 0, 2)]
    assert abs(sum(m) - 1) < 1e-6


class MotorFalso:
    def __init__(self, p_leg, serie="Series 15"):
        self.P, self.serie, self.puestas = _P(p_leg), serie, 0
        self.hoy = {}        # partidos de hoy que tiene el historial (por defecto, todos)

    def jugados_hoy(self, jugador, ahora=None):
        return self.hoy.get(jugador, 99)

    def probabilidades(self, j1, j2, ahora, T=4):
        return self.P

    def serie_actual(self):
        return self.serie

    def ponerse_al_dia(self, ahora, forzar=False):
        self.puestas += 1
        return 0


def _montar_v3(precio_davies, motor):
    odds = copy.deepcopy(ODDS)
    mk = odds["bookmakerOdds"]["winamax.es"]["markets"]["191"]["outcomes"]
    mk["191"]["players"]["0"]["price"] = precio_davies
    datos = Datos()
    for p in datos.calendario[J][:4]:
        p["estado"] = "terminado"
    datos.contados["David Davies"] = 2
    hoja, notif, api = HojaMemoria(), Notif(), Api(odds)
    v = Vigia(hoja, notif, datos, AJ, reloj=RELOJ, api=api, v3=motor)
    RELOJ.t = datetime(2026, 10, 30, 17, 21, tzinfo=M)
    return v, hoja, notif


def test_vigia_avisa_con_la_regla_favorito_y_anota_el_v3():
    motor = MotorFalso(0.70)
    v, hoja, notif = _montar_v3(1.30, motor)
    v.ciclo()
    assert motor.puestas == 1
    assert len(notif.enviados) == 1
    n = notif.enviados[0]
    assert n["titulo"] == "💰 Davies – van de Pas · 17:30"
    assert n["texto"].startswith("✅ Gana Davies (favorito) → 5 €")
    tipos = [d["tipo"] for d in hoja.logs]
    assert tipos == ["v3", "aviso"]
    assert "semana normal" in hoja.logs[0]["detalle"] and "FAVORITO" in hoja.logs[0]["detalle"]
    assert hoja.filas_winamax()        # la lectura se sigue guardando para la app


def test_vigia_sin_regla_no_avisa_pero_anota():
    v, hoja, notif = _montar_v3(1.56, MotorFalso(0.55))
    v.ciclo()
    assert notif.enviados == []
    assert [d["tipo"] for d in hoja.logs] == ["v3"] and "ninguna regla" in hoja.logs[0]["detalle"]


def test_enlace_de_la_app_de_winamax_con_la_apuesta_en_el_boleto():
    from vigia.boton import enlace_boleto_app
    assert enlace_boleto_app("76162502", "730867260-2265021376") == (
        "wam://betting?target=/match/76162502&b=730867260&o=2265021376")
    assert enlace_boleto_app("76162502", "") is None
    assert enlace_boleto_app("76162502", "x-1") is None
    assert enlace_boleto_app("", "1-2") is None


def test_las_cuotas_de_la_api_traen_los_ids_de_winamax():
    from vigia import oddspapi
    from vigia.boton import decodificar, preparar
    from tests.test_vigia_api import PARTIDOS
    f = oddspapi.buscar_partido(PARTIDOS, "David Davies", "Benito van de Pas")
    datos = decodificar(oddspapi.codificar(oddspapi.traducir(ODDS, f, 0)))
    r = preparar(datos, ["David Davies", "Benito van de Pas"], [("David Davies", "Benito van de Pas")])
    gana = {s["sel"]["jugador"]: s["wm"] for s in r["selecciones"] if s["sel"]["tipo"] == "ganador"}
    assert gana[1] == "730867260-2265021376" and gana[2] == "730867260-2265021377"


def test_el_aviso_pone_la_apuesta_en_el_boleto_de_winamax():
    v, hoja, notif = _montar_v3(1.30, MotorFalso(0.70))
    v.ciclo()
    acciones = notif.enviados[0]["acciones"]
    assert [e for e, _ in acciones] == ["Abrir en la app", "Winamax", "Boleto (app)"]
    assert acciones[1][1].endswith("/apuestas-deportivas/match/76162502")
    assert acciones[2][1] == "wam://betting?target=/match/76162502&b=730867260&o=2265021376"


def test_aviso_suelto_espera_a_que_el_modelo_tenga_el_partido_previo():
    motor = MotorFalso(0.70)
    motor.hoy = {"David Davies": 1, "Benito van de Pas": 2}    # le falta el ultimo de Davies
    v, hoja, notif = _montar_v3(1.30, motor)
    v.ciclo()
    assert notif.enviados == []
    assert [x for x in v.api.pedidas if x != "partidos"] == []     # ni gasta la lectura
    assert motor.puestas >= 2                  # ademas de la vuelta normal, se lo pide al momento
    assert any("el modelo aún no tiene" in m for m in v._esperas.values())
    motor.hoy["David Davies"] = 2              # la web ya lo publica
    RELOJ.t += timedelta(minutes=1)
    v.ciclo()
    assert len(notif.enviados) == 1 and "Gana Davies" in notif.enviados[0]["texto"]


def test_aviso_suelto_sin_el_partido_previo_si_ya_va_a_empezar():
    motor = MotorFalso(0.70)
    motor.hoy = {"David Davies": 1}
    v, hoja, notif = _montar_v3(1.30, motor)
    RELOJ.t = datetime(2026, 10, 30, 17, 28, tzinfo=M)      # 2 min antes: no se espera mas
    v.ciclo()
    assert len(notif.enviados) == 1


def test_vigia_propone_la_doble_con_otro_favorito_pendiente():
    motor = MotorFalso(0.70)
    v, hoja, notif = _montar_v3(1.30, motor)
    v._dia = "2026-10-30"
    v._favoritos["Otro vs Partido (Grupo C Viernes, 6)"] = {
        "texto_corto": "Gana Otro", "cuota": 1.25, "t": RELOJ.t.timestamp() + 1800}
    v.ciclo()
    assert "🔗 Doble: Gana Otro + Gana Davies · cuota 1,62 → 2,5 €" in notif.enviados[0]["texto"]


def _fila_wm(fecha, lectura, sel, cuota, resultado, j1="Fuerte Uno", j2="Rival 3"):
    import json
    return {"fecha": fecha, "hora": "17:00", "lectura": lectura, "match_id": "999",
            "inicio": f"{fecha} 18:00", "j1": j1, "j2": j2, "seleccion_json": json.dumps(sel),
            "seleccion": f"sel {sel}", "mercado": "Ganador", "cuota": cuota, "resultado": resultado}


def test_si_las_hubieras_hecho_todas_con_reglas_nuevas(tmp_path):
    from vigia.registro import resumen_apuestas
    _csv(tmp_path / "modus_partidos.csv")
    motor = v3.MotorV3(tmp_path, bajar=lambda u: "<main></main>", pausa=0)
    filas = [_fila_wm("2026-10-20", 1, {"tipo": "ganador", "jugador": 1}, 1.25, "ganada"),
             _fila_wm("2026-10-20", 1, {"tipo": "ganador", "jugador": 2}, 3.80, "perdida"),
             # otro partido en el que nada cumple ninguna regla
             _fila_wm("2026-10-21", 5, {"tipo": "ganador", "jugador": 1}, 1.90, "perdida",
                      j1="Rival 1", j2="Rival 2"),
             _fila_wm("2026-10-21", 5, {"tipo": "ganador", "jugador": 2}, 1.90, "ganada",
                      j1="Rival 1", j2="Rival 2")]
    for f in filas[2:]:
        f["match_id"] = "998"
    todas, detalle = v3.simulacion_todas_v3(filas, motor)
    assert len(todas) == 1 and todas[0]["regla"] == "FAVORITO" and todas[0]["importe"] == 5.0
    assert todas[0]["seleccion"].endswith("(favorito)")
    r = resumen_apuestas(todas, solo_apostadas=False)
    assert abs(r["beneficio"] - 1.25) < 1e-9
    assert [d["cuenta"] for d in detalle] == [True, False]
    assert detalle[1]["motivo"].startswith("ninguna regla")


def test_calcular_partido_usa_el_v3_si_hay_motor(tmp_path):
    from modelo.motor import calcular_partido
    _csv(tmp_path / "modus_partidos.csv")
    d1 = {"nombre_original": "Fuerte Uno", "PR": 60.0, "lam_180": 1.0}
    d2 = {"nombre_original": "Rival 3", "PR": 60.0, "lam_180": 1.0}
    viejo = calcular_partido(d1, d2)
    assert "v3" not in viejo and abs(viejo["p1"] - viejo["p2"]) < 0.2
    mv.usar_motor(v3.MotorV3(tmp_path, bajar=lambda u: "", pausa=0))
    try:
        nuevo = calcular_partido(d1, d2)
        assert nuevo["v3"] and nuevo["p1"] > 0.75 and abs(sum(nuevo["dist"].values()) - 1) < 1e-9
        # jugador sin historial: el modelo de siempre
        assert "v3" not in calcular_partido(d1, dict(d2, nombre_original="Nadie"))
        (v1, v2), m180, quien, hc, legs, fin = mv.mercados_app(
            mv.motor().probabilidades("Fuerte Uno", "Rival 3"))
        assert abs(v1 + v2 - 1) < 1e-9 and abs(sum(quien) - 1) < 1e-6
        assert abs(hc["J1 -1.5 Legs"] + hc["J2 +1.5 Legs"] - 1) < 1e-9
        assert abs(legs["Más de 5.5"] + legs["Menos de 5.5"] - 1) < 1e-9
        assert set(m180) == {"J1 +0.5", "J1 +1.5", "J2 +0.5", "J2 +1.5", "Ambos +0.5",
                             "Total +1.5", "Total +2.5"}
    finally:
        mv.usar_motor(None)


def test_fuera_de_muestra_no_mira_el_futuro(tmp_path):
    _csv(tmp_path / "modus_partidos.csv")
    partidos = mv.cargar_partidos(tmp_path / "modus_partidos.csv")
    t0 = partidos[0]["t"] - timedelta(hours=1)
    out = mv.probabilidades_fuera_de_muestra(partidos, [(t0, "Fuerte Uno", "Rival 3", "a"),
                                                        (partidos[-1]["t"], "Fuerte Uno", "Rival 3", "b")])
    assert out["a"]["rasgos"]["n1"] == 0 and abs(out["a"]["p1"] - 0.5) < 0.1
    assert out["b"]["rasgos"]["n1"] == len(partidos) - 1 and out["b"]["p1"] > 0.75


def test_motor_compartido_no_baja_la_web_en_cada_recarga(tmp_path, monkeypatch):
    _csv(tmp_path / "modus_partidos.csv")
    llamadas = []
    monkeypatch.setattr(v3, "_COMPARTIDO", {"motor": None, "t": 0.0})
    monkeypatch.setattr(v3.MotorV3, "crear",
                        classmethod(lambda cls: v3.MotorV3(tmp_path, bajar=lambda u: "", pausa=0)))
    monkeypatch.setattr(v3.MotorV3, "ponerse_al_dia",
                        lambda self, ahora, forzar=False, max_paginas=8: llamadas.append(1))
    try:
        m = v3.motor_compartido()
        assert m is v3.motor_compartido() and len(llamadas) == 1   # la 2.a vez no baja nada
        assert mv.motor() is m
    finally:
        mv.usar_motor(None)


# ── Pestana 'recomendaciones' ────────────────────────────────────────────────

def test_el_aviso_queda_en_recomendaciones_con_todos_sus_datos():
    v, hoja, notif = _montar_v3(1.30, MotorFalso(0.70))
    v.ciclo()
    recs = hoja.recomendaciones()
    assert len(recs) == 1
    f = recs[0]
    assert f["regla"] == "FAVORITO" and f["cuota"] == 1.30 and f["importe"] == 5.0
    assert f["seleccion"] == "Gana Davies (favorito)" and f["origen"] == "aviso"
    assert f["j1"] and f["j2"] and f["partido"] == f"{f['j1']} vs {f['j2']}"
    assert f["fecha"] == "2026-10-30" and f["hora"] == "17:21" and f["inicio"].startswith("2026-10-30 ")
    assert 0 < f["p_modelo"] < 1 and 0 < f["p_winamax"] < 1 and f["cuota_min"] <= 1.30
    assert abs(f["edge"] - (f["p_modelo"] * 1.30 - 1)) < 1e-3
    assert f["semana"].startswith("normal") and f["seleccion_json"] and f["resultado"] == ""
    assert {"nivel_j1", "nivel_j2", "dif_elo", "partidos_j1", "partidos_j2"} <= set(f)


def test_la_doble_tambien_queda_y_se_liquida_con_sus_dos_apuestas():
    motor = MotorFalso(0.70)
    v, hoja, notif = _montar_v3(1.30, motor)
    v._dia = "2026-10-30"
    v._favoritos["Otro vs Partido (Grupo C Viernes, 6)"] = {
        "texto_corto": "Gana Otro", "cuota": 1.25, "p": 0.85, "id": "OTRO-1",
        "partido": "Otro vs Partido", "t": RELOJ.t.timestamp() + 1800}
    v.ciclo()
    recs = hoja.recomendaciones()
    assert [f["regla"] for f in recs] == ["FAVORITO", "DOBLE"]
    doble = recs[1]
    assert doble["cuota"] == 1.62 and doble["importe"] == 2.5
    assert doble["ids_doble"] == f"OTRO-1,{recs[0]['id']}"
    assert doble["seleccion"] == "Gana Otro + Gana Davies"
    # la otra apuesta de la doble ya estaba apuntada y ganada
    hoja.anadir_recomendaciones([{"id": "OTRO-1", "regla": "FAVORITO", "resultado": "ganada",
                                  "fecha": "2026-10-30", "importe": 5, "cuota": 1.25}])
    v._partido_real = lambda f, cache: ({"orden": 4}, J, False)
    v._resultado_real = lambda f, cache: (4, 2, 1, 0)       # gana J1 (Davies)
    v.liquidar()
    recs = {f["id"]: f for f in hoja.recomendaciones()}
    fav = recs[doble["ids_doble"].split(",")[1]]
    assert fav["resultado"] == "ganada" and fav["marcador"] == "4-2 · 180s 1-0"
    assert fav["beneficio"] == 1.5 and fav["n_partido"] == 5
    assert recs[doble["id"]]["resultado"] == "ganada"
    assert recs[doble["id"]]["beneficio"] == round(2.5 * 0.62, 2)


def test_recomendacion_perdida():
    v, hoja, notif = _montar_v3(1.30, MotorFalso(0.70))
    v.ciclo()
    v._partido_real = lambda f, cache: ({"orden": 4}, J, False)
    v._resultado_real = lambda f, cache: (1, 4, 0, 2)
    assert v.liquidar() >= 1
    f = hoja.recomendaciones()[0]
    assert f["resultado"] == "perdida" and f["beneficio"] == -5.0 and f["marcador"] == "1-4 · 180s 0-2"


def test_reconstruye_las_recomendaciones_de_antes(tmp_path):
    _csv(tmp_path / "modus_partidos.csv")
    motor = v3.MotorV3(tmp_path, bajar=lambda u: "<main></main>", pausa=0)
    viejas = [dict(_fila_wm("2026-12-08", 1, {"tipo": "ganador", "jugador": 1}, 1.25, "ganada"),
                   fuente="vigia", hora="12:00"),     # antes del vigia nuevo: no cuenta
              dict(_fila_wm("2026-12-08", 2, {"tipo": "ganador", "jugador": 1}, 1.25, "ganada"),
                   fuente="vigia", hora="18:00", match_id="555", inicio="2026-12-08 18:30"),
              dict(_fila_wm("2026-12-08", 2, {"tipo": "ganador", "jugador": 2}, 3.80, "perdida"),
                   fuente="vigia", hora="18:00", match_id="555", inicio="2026-12-08 18:30"),
              dict(_fila_wm("2026-12-09", 3, {"tipo": "ganador", "jugador": 1}, 1.25, ""),
                   fuente="boton", hora="18:00", match_id="556")]   # del boton: no cuenta
    filas = v3.reconstruir_recomendaciones(viejas, motor)
    assert len(filas) == 1
    f = filas[0]
    assert f["regla"] == "FAVORITO" and f["origen"] == "reconstruida" and f["importe"] == 5.0
    assert f["resultado"] == "ganada" and f["beneficio"] == 1.25 and f["match_id"] == "555"
    # el vigia lo hace una vez al arrancar, solo si la pestana esta vacia
    hoja = HojaMemoria(winamax=viejas)
    vig = Vigia(hoja, None, None, AJ, v3=motor)
    vig._reconstruir_recomendaciones()
    vig._recom_revisadas = False
    vig._reconstruir_recomendaciones()
    assert len(hoja.recomendaciones()) == 1


def test_resumen_de_recomendaciones_por_regla():
    from vigia.registro import resumen_recomendaciones
    filas = [{"regla": "FAVORITO", "importe": 5, "cuota": 1.3, "resultado": "ganada"},
             {"regla": "FAVORITO", "importe": 5, "cuota": 1.2, "resultado": "perdida"},
             {"regla": "HCAP", "importe": 2.5, "cuota": 2.0, "resultado": "ganada"},
             {"regla": "HCAP", "importe": 2.5, "cuota": 2.0, "resultado": ""},
             {"regla": "NO_FAV", "importe": 0, "cuota": 2.0, "resultado": "ganada"}]   # sin tope
    r = resumen_recomendaciones(filas)
    assert r["FAVORITO"]["liquidadas"] == 2 and abs(r["FAVORITO"]["beneficio"] - (1.5 - 5)) < 1e-9
    assert r["HCAP"]["pendientes"] == 1 and r["HCAP"]["beneficio"] == 2.5
    assert r["TOTAL"]["n"] == 4 and abs(r["TOTAL"]["roi"] - (-1.0 / 12.5)) < 1e-9
    assert "NO_FAV" not in r


# ── Combinadas de favoritos con tiempo ───────────────────────────────────────

def _pata(clave, t, cuota=1.25, p=0.85, k=1):
    fila = {"id": f"P{k}", "fecha": "2026-10-30", "partido": f"A{k} vs B{k}", "j1": f"A{k}",
            "j2": f"B{k}", "jornada": J, "regla": "PATA", "importe": 0, "cuota": cuota,
            "seleccion": f"Gana A{k} (favorito)", "seleccion_json": '{"jugador": 1, "tipo": "ganador"}',
            "inicio": "2026-10-30 18:00", "origen": "combinada"}
    return {"clave": clave, "t": t, "hora": "18:00", "fila": fila, "id": f"P{k}",
            "match_id": str(700000 + k), "wm": f"{80 + k}-{90 + k}",
            "partido": fila["partido"], "inicio": fila["inicio"], "cuota": cuota, "p": p,
            "cuota_min": 1.12, "texto_corto": f"Gana A{k}", "partido_corto": f"A{k}–B{k}"}


def test_agrupa_de_tres_en_tres_y_espera_por_la_tercera():
    ahora = 1_000_000.0
    cinco = [_pata(f"c{i}", ahora + 3600 * (i + 2), k=i) for i in range(5)]
    assert [len(g) for g in v3.agrupar_combinadas(cinco, ahora)] == [3, 2]
    # quedan partidos por leer y la doble empieza en mas de 1 h: espera una tercera
    assert [len(g) for g in v3.agrupar_combinadas(cinco, ahora, quedan_por_leer=True)] == [3]
    pronto = [_pata("a", ahora + 1800, k=1), _pata("b", ahora + 5400, k=2)]
    assert [len(g) for g in v3.agrupar_combinadas(pronto, ahora, quedan_por_leer=True)] == [2]
    assert v3.agrupar_combinadas([_pata("a", ahora + 1800)], ahora) == []
    titulo, texto, cuota, minima = v3.texto_combinada(cinco[:3])
    assert titulo == "🔗 Triple de favoritos · cuota 1,95" and cuota == 1.95
    assert texto.splitlines()[0] == "✅ Gana A0 (A0–B0, 18:00) @1,25"
    assert texto.splitlines()[-1] == "Triple: cuota 1,95 · aguanta hasta 1,40 → 2,5 €"


def test_favorito_con_tiempo_espera_a_los_partidos_previos_y_se_lee_una_vez():
    motor = MotorFalso(0.70)
    v, hoja, notif = _montar_v3(1.30, motor)
    RELOJ.t = datetime(2026, 10, 30, 16, 30, tzinfo=M)      # 1 h antes de Davies-van de Pas
    v.datos.calendario[J][3]["estado"] = "pendiente"         # Davies aun juega antes
    v.ciclo()
    assert not any(v._combi_patas.values()) and not v._combi_lecturas    # ni la lee
    # ya lo jugo, pero el modelo aun no tiene ese partido: tampoco
    v.datos.calendario[J][3]["estado"] = "terminado"
    motor.hoy = {"David Davies": 1, "Benito van de Pas": 2}
    RELOJ.t += timedelta(minutes=6)
    v.ciclo()
    assert not any(v._combi_patas.values()) and not v._combi_lecturas
    # el modelo ya lo tiene: se lee
    motor.hoy["David Davies"] = 2
    RELOJ.t += timedelta(minutes=6)
    v.ciclo()
    patas = {c: x for c, x in v._combi_patas.items() if x}
    assert len(patas) == 1
    pata = next(iter(patas.values()))
    assert pata["cuota"] == 1.30 and pata["texto_corto"] == "Gana Davies" and pata["hora"] == "17:30"
    assert pata["fila"]["regla"] == "PATA" and pata["fila"]["importe"] == 0
    assert sum(v._combi_lecturas.values()) == 1
    assert not any(n["titulo"].startswith("🔗") for n in notif.enviados)  # una sola pata
    RELOJ.t += timedelta(minutes=16)
    v.ciclo()
    assert sum(v._combi_lecturas.values()) == 1          # no la vuelve a leer


def test_motor_cuenta_los_partidos_de_hoy_de_un_jugador(tmp_path):
    _csv(tmp_path / "modus_partidos.csv")
    motor = v3.MotorV3(tmp_path, bajar=lambda u: "", pausa=0)
    noche = datetime(2026, 9, 1, 23, 30, tzinfo=ZoneInfo("Europe/London"))
    assert motor.jugados_hoy("Fuerte Uno", noche) == 6
    assert motor.jugados_hoy("fuerte  uno", noche) == 6
    assert motor.jugados_hoy("Fuerte Uno", noche + timedelta(days=1)) == 12
    assert motor.jugados_hoy("Nadie", noche) == 0


def test_combinadas_simuladas_solo_con_patas_al_dia():
    def fav(k, j1, j2, uk, res="ganada"):
        ini = (datetime(2026, 12, 10, *uk) + timedelta(hours=1)).strftime("%Y-%m-%d %H:%M")
        return {"regla": "FAVORITO", "fecha": "2026-12-10", "inicio": ini, "hora": "10:00",
                "j1": j1, "j2": j2, "partido": f"{j1} vs {j2}", "seleccion": f"Gana {j1} (favorito)",
                "cuota": 1.25, "p_modelo": 0.85, "resultado": res, "k": k}
    patas = [fav(1, "A", "B", (15, 0)), fav(2, "C", "D", (15, 30)), fav(3, "E", "F", (16, 0)),
             fav(4, "A", "C", (17, 0)), fav(5, "G", "H", (17, 30)),
             fav(6, "B", "E", (16, 20))]       # E juega a las 16:00: el modelo no la tendria a tiempo
    partidos = [{"t": datetime(2026, 12, 10, *x["_uk"]), "p1": x["j1"], "p2": x["j2"]}
                for x in [dict(p, _uk=uk) for p, uk in zip(patas, [(15, 0), (15, 30), (16, 0),
                                                                   (17, 0), (17, 30), (16, 20)])]]
    out = v3.combinadas_simuladas(patas, partidos)
    assert [(c["regla"], c["partido"]) for c in out] == [
        ("TRIPLE", "A vs B + C vs D + E vs F"), ("DOBLE", "A vs C + G vs H")]
    # sin el historial: todas las del dia, en orden de hora
    assert [c["regla"] for c in v3.combinadas_simuladas(patas)] == ["TRIPLE", "TRIPLE"]


def test_avisa_triple_y_doble_y_las_liquida():
    v, hoja, notif = _montar_v3(1.30, MotorFalso(0.70))
    RELOJ.t = datetime(2026, 10, 30, 15, 0, tzinfo=M)
    for p in v.datos.calendario[J]:
        p["estado"] = "pendiente"
    ahora = RELOJ.t.timestamp()
    v._favorito_con_tiempo = lambda jornada, p, clave, ahora_dt: _pata(
        clave, ahora + 3600 * (p["orden"] + 1), k=p["orden"])
    v._combinadas(RELOJ.t, "2026-10-30")
    assert [n["titulo"].split(" · ")[0] for n in notif.enviados] == [
        "🔗 Triple de favoritos", "🔗 Doble de favoritos"]
    assert notif.enviados[0]["enlace"].endswith("?seccion=recomendadas")
    assert [e for e, _ in notif.enviados[0]["acciones"]] == ["Gana A0", "Gana A1", "Gana A2"]
    assert [e for e, _ in notif.enviados[1]["acciones"]] == ["Ver en la app", "Gana A3", "Gana A4"]
    assert notif.enviados[0]["acciones"][1][1] == "wam://betting?target=/match/700001&b=81&o=91"
    recs = hoja.recomendaciones()
    assert [f["regla"] for f in recs] == ["PATA"] * 3 + ["TRIPLE"] + ["PATA"] * 2 + ["DOBLE"]
    triple = recs[3]
    assert triple["ids_doble"] == "P0,P1,P2" and triple["importe"] == 2.5 and triple["cuota"] == 1.95
    assert abs(triple["edge"] - (0.85 ** 3 * 1.95 - 1)) < 1e-3
    assert len(v._combi_usados) == 5
    # el mismo dia no se repiten (aunque el vigia se reinicie: lo lee de vigia_log)
    v._combi_t = None
    v._combinadas(RELOJ.t, "2026-10-30")
    v2 = Vigia(hoja, notif, v.datos, AJ, reloj=RELOJ, api=v.api, v3=v.v3)
    v2._cargar_dia("2026-10-30")
    assert v2._combi_usados == v._combi_usados and len(notif.enviados) == 2
    # todas las patas ganan: la triple gana
    v._partido_real = lambda f, cache: ({"orden": 0}, J, False)
    v._resultado_real = lambda f, cache: (4, 1, 0, 0)
    v.liquidar()
    recs = {f["id"]: f for f in hoja.recomendaciones()}
    assert recs[triple["id"]]["resultado"] == "ganada"
    assert recs[triple["id"]]["beneficio"] == round(2.5 * 0.95, 2)
    assert recs["P0"]["beneficio"] == 0.0


# ── Regla de prueba MOVIMIENTO (seguir el dinero) ────────────────────────────

def _historico(odds, cambios, t0="2026-10-30T10:00:00.000Z", t1="2026-10-30T15:20:00.000Z"):
    """Historial de OddsPapi a partir de unas cuotas: cada salida abre con
    cambios[oid] (si esta) y acaba con su cuota de ahora."""
    mks = {}
    for mid, mk in odds["bookmakerOdds"]["winamax.es"]["markets"].items():
        outs = {}
        for oid, oc in mk["outcomes"].items():
            ahora = oc["players"]["0"]["price"]
            outs[oid] = {"players": {"0": [
                {"price": cambios.get(oid, ahora), "createdAt": t0, "active": True},
                {"price": ahora, "createdAt": t1, "active": True}]}}
        mks[mid] = {"outcomes": outs}
    return {"bookmakers": {"winamax.es": {"markets": mks}}}


def test_de_historico_da_la_apertura_y_la_ultima():
    from vigia import oddspapi
    hist = _historico(ODDS, {"191": 1.70})
    ap, primera = oddspapi.de_historico(hist, "apertura")
    ul, _ = oddspapi.de_historico(hist, "ultima")
    precio = lambda o, oid: o["bookmakerOdds"]["winamax.es"]["markets"]["191"]["outcomes"][oid]["players"]["0"]["price"]  # noqa: E731
    assert precio(ap, "191") == 1.70 and precio(ul, "191") == 1.56 and precio(ap, "192") == 2.25
    assert primera == "2026-10-30T10:00:00.000Z"


def test_regla_movimiento_solo_ganador_y_handicap_que_bajan_en_su_franja():
    s = lambda sel, c: {"sel": sel, "cuota": c}  # noqa: E731
    g1, g2 = {"tipo": "ganador", "jugador": 1}, {"tipo": "ganador", "jugador": 2}
    h1 = {"tipo": "handicap", "jugador": 1, "linea": -1.5}
    h25 = {"tipo": "handicap", "jugador": 1, "linea": -2.5}
    tl = {"tipo": "total_legs", "linea": 5.5, "lado": "mas"}
    ahora = [s(g1, 1.80), s(g2, 2.00), s(h1, 2.10), s(h25, 2.40), s(tl, 1.70)]
    apertura = [s(g1, 1.90), s(g2, 1.95), s(h1, 2.20), s(h25, 2.60), s(tl, 1.90)]
    ap = v3.apuestas_movimiento(ahora, apertura, _P(0.55), lambda sel: f"sel {sel['tipo']}")
    assert [(a["sel"], a["cuota"], a["cuota_apertura"]) for a in ap] == [(g1, 1.80, 1.90), (h1, 2.10, 2.20)]
    assert ap[0]["regla"] == "MOVIMIENTO" and ap[0]["ev"]["importe"] == 2.5
    # fuera de 1,40-2,50 o bajada de menos de 0,5 %: no
    assert v3.apuestas_movimiento([s(g1, 1.30)], [s(g1, 1.45)], None, str) == []
    assert v3.apuestas_movimiento([s(g1, 1.80)], [s(g1, 1.805)], None, str) == []


class ApiConHistorico(SimpleNamespace):
    casa = "winamax.es"

    def partidos(self, ahora):
        self.pedidas.append("partidos")
        from tests.test_vigia_api import PARTIDOS
        return PARTIDOS

    def cuotas(self, fixture_id):
        self.pedidas.append(fixture_id)
        return self.odds

    def historico(self, fixture_id):
        self.pedidas.append("hist " + fixture_id)
        return self.hist


def test_vigia_avisa_de_la_cuota_que_baja_una_vez():
    v, hoja, notif = _montar_v3(1.56, MotorFalso(0.55))
    v.api = ApiConHistorico(pedidas=[], odds=copy.deepcopy(ODDS),
                            hist=_historico(ODDS, {"191": 1.70}))
    RELOJ.t = datetime(2026, 10, 30, 16, 30, tzinfo=M)      # 1 h antes de Davies-van de Pas
    v.datos.calendario[J][3]["estado"] = "pendiente"         # su aviso suelto aun no toca
    v.ciclo()
    movs = [n for n in notif.enviados if n["titulo"].startswith("📉")]
    assert len(movs) == 1
    assert movs[0]["titulo"] == "📉 Davies – van de Pas · 17:30"
    assert movs[0]["texto"].startswith("✅ Gana Davies (🧪 cuota bajando) → 2,5 €")
    assert "abrió a 1,70 (-8 %)" in movs[0]["texto"]
    rec = [f for f in hoja.recomendaciones() if f["regla"] == "MOVIMIENTO"]
    assert len(rec) == 1 and rec[0]["cuota"] == 1.56 and rec[0]["cuota_apertura"] == 1.70
    assert rec[0]["importe"] == 2.5 and rec[0]["cuota_min"] == ""
    assert v.api.pedidas.count("hist id1903399476162502") == 1
    RELOJ.t += timedelta(minutes=6)
    v.ciclo()
    assert v.api.pedidas.count("hist id1903399476162502") == 1     # una vez por partido
    v2 = Vigia(hoja, notif, v.datos, AJ, reloj=RELOJ, api=v.api, v3=v.v3)
    v2._cargar_dia("2026-10-30")
    assert any("Davies" in c for c in v2._mov_hechos)


def test_movimiento_no_mira_si_aun_falta_mucho_o_si_no_bajo():
    v, hoja, notif = _montar_v3(1.56, MotorFalso(0.55))
    v.api = ApiConHistorico(pedidas=[], odds=copy.deepcopy(ODDS), hist=_historico(ODDS, {}))
    v.datos.calendario[J][3]["estado"] = "pendiente"
    RELOJ.t = datetime(2026, 10, 30, 15, 0, tzinfo=M)       # 2 h 30 min antes: aun no
    v.ciclo()
    assert not any(x.startswith("hist") for x in v.api.pedidas)
    RELOJ.t = datetime(2026, 10, 30, 16, 40, tzinfo=M)      # 50 min antes, cuota quieta
    v.ciclo()
    assert sum(x.startswith("hist") for x in v.api.pedidas) == 1
    assert not any(n["titulo"].startswith("📉") for n in notif.enviados)


def test_combinadas_simuladas_con_las_favorito_de_cada_dia():
    def fav(fecha, ini, res, cuota=1.25):
        return {"fecha": fecha, "inicio": f"{fecha} {ini}", "hora": ini, "regla": "FAVORITO",
                "partido": f"P{ini}", "seleccion": f"Gana X{ini} (favorito)", "cuota": cuota,
                "p_modelo": 0.85, "resultado": res}
    apuestas = [fav("2026-11-01", "18:00", "ganada"), fav("2026-11-01", "18:30", "ganada"),
                fav("2026-11-01", "19:00", "ganada"), fav("2026-11-01", "19:30", "perdida"),
                fav("2026-11-01", "20:00", "ganada"), fav("2026-11-02", "18:00", "ganada"),
                {"fecha": "2026-11-01", "regla": "HCAP", "cuota": 2.0, "resultado": "ganada"}]
    c = v3.combinadas_simuladas(apuestas)
    assert [(x["fecha"], x["regla"], x["resultado"]) for x in c] == [
        ("2026-11-01", "TRIPLE", "ganada"), ("2026-11-01", "DOBLE", "perdida")]
    assert c[0]["cuota"] == 1.95 and c[0]["importe"] == 2.5
    assert c[0]["seleccion"] == "Gana X18:00 + Gana X18:30 + Gana X19:00"


def test_mas180_tambien_con_cuota_alta_y_mucho_edge():
    P = _P(0.5, (0.18, 0.3))                  # el modelo le da ~23 % al jugador 1
    alta = _sel("mas_180", 5.40, quien=1)     # edge ~ +23 %
    poco = _sel("mas_180", 4.80, quien=1)     # edge ~ +9 %: no llega
    ap = v3.apuestas(P, [alta], True, _texto)
    assert [a["regla"] for a in ap] == ["MAS180"] and ap[0]["ev"]["importe"] == 2.5
    assert v3.apuestas(P, [poco], True, _texto) == []
    assert v3.apuestas(P, [alta], False, _texto) == []     # solo semanas normales
    assert v3.apuestas(P, [_sel("mas_180", 6.5, quien=1)], True, _texto) == []   # fuera del tramo
