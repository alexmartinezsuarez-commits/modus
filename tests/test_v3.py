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
