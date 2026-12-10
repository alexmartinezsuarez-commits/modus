"""Pestana 'Recomendadas' de la app (recomendadas_ui.py) con filas de prueba."""

from streamlit.testing.v1 import AppTest


def _app():
    import recomendadas_ui as r
    r.es_admin = lambda: True
    filas = [
        {"id": "a-1", "fecha": "2026-12-08", "hora": "18:05", "inicio": "2026-12-08 18:15",
         "partido": "A vs B", "regla": "FAVORITO", "mercado": "Ganador",
         "seleccion": "Gana A (favorito)", "cuota": "1.3", "cuota_min": "1.12", "p_modelo": "0.85",
         "p_winamax": "0.74", "edge": "0.105", "importe": "5", "resultado": "ganada",
         "marcador": "4-2 · 180s 1-0", "semana": "normal (Series 15)", "nivel_j1": "92.1",
         "nivel_j2": "84.0", "dif_elo": "35", "partidos_j1": "120", "partidos_j2": "40",
         "origen": "aviso"},
        {"id": "a-2", "fecha": "2026-12-09", "hora": "12:05", "inicio": "", "partido": "C vs D",
         "regla": "HCAP", "mercado": "Hándicap", "seleccion": "C −1,5 (🧪 hándicap)",
         "cuota": "1.9", "p_modelo": "0.6", "importe": "2.5", "resultado": "",
         "origen": "reconstruida"},
        {"id": "a-1+a-3", "fecha": "2026-12-09", "regla": "DOBLE", "seleccion": "Gana A + Gana E",
         "cuota": "1.62", "importe": "2.5", "resultado": "perdida"},
        {"id": "P1", "fecha": "2026-12-09", "regla": "PATA", "seleccion": "Gana E (favorito)",
         "cuota": "1.25", "importe": "0", "resultado": ""},
    ]
    r.cargar_recomendaciones = lambda: (filas, "")
    r.cargar_recomendaciones.clear = lambda: None
    r.render_recomendaciones()


def test_pestana_recomendadas():
    at = AppTest.from_function(_app)
    at.run(timeout=30)
    assert not at.exception
    metricas = {m.label: m.value for m in at.metric}
    assert metricas["Beneficio"] == "-1,00 €" and metricas["ROI"] == "-13,3 %"
    assert metricas["Apuestas"] == "3"
    assert [s.value for s in at.subheader] == ["⏳ Pendientes (1)", "Por regla", "Todas"]


def _app_ahora():
    import apuestas_ui as a
    a.es_admin = lambda: True
    filas = [
        {"fecha": "2026-11-02", "hora": "18:05", "inicio": "2026-11-02 18:15", "partido": "A vs B",
         "regla": "FAVORITO", "mercado": "Ganador", "seleccion": "Gana A (favorito)", "cuota": "1.3",
         "p_modelo": 0.85, "edge": 0.105, "importe": 5.0, "resultado": "ganada"},
        {"fecha": "2026-11-02", "regla": "TRIPLE", "seleccion": "Gana A + Gana C + Gana E",
         "cuota": 1.95, "importe": 2.5, "resultado": "perdida", "p_modelo": 0.6, "edge": 0.17},
    ]
    a._simulacion = lambda: (filas, [{"fecha": "2026-11-02", "partido": "A vs B", "cuenta": True,
                                       "motivo": "", "apuesta": filas[0]}], "")
    a.render_apuestas_ahora()


def test_pestana_apuestas_con_las_reglas_de_ahora():
    at = AppTest.from_function(_app_ahora)
    at.run(timeout=30)
    assert not at.exception
    metricas = {m.label: m.value for m in at.metric}
    assert metricas["Beneficio"] == "-1,00 €" and metricas["Apuestas"] == "2"
    assert "Por regla" in [s.value for s in at.subheader]


class _Hoja:
    def __init__(self, valores):
        self.valores, self.limpiado, self.anadidas = valores, None, []

    def get_all_values(self):
        return self.valores

    def append_rows(self, filas, value_input_option=None):
        self.anadidas.extend(filas)

    def batch_clear(self, rangos):
        self.limpiado = rangos


def test_archivar_mis_apuestas_las_mueve_al_archivo(monkeypatch):
    import alertas_ui
    alertas = _Hoja([["id", "fecha"], ["1", "2026-11-01"], ["", ""], ["2", "2026-11-02"]])
    archivo = _Hoja([["id", "fecha"]])
    monkeypatch.setattr(alertas_ui, "_hoja_alertas", lambda: (alertas, ""))
    monkeypatch.setattr(alertas_ui, "_pestana", lambda nombre, cols: (archivo, ""))
    ok, texto = alertas_ui.archivar_alertas()
    assert ok and texto.startswith("2 apuestas movidas")
    assert archivo.anadidas == [["1", "2026-11-01"], ["2", "2026-11-02"]]
    assert alertas.limpiado == ["A2:B4"]


def _app_value_bets():
    import streamlit as st
    import cuotas_url as c
    from pathlib import Path
    from vigia import v3 as v3mod
    from modelo import v3 as mv
    m = v3mod.MotorV3(Path(c.__file__).resolve().parent / "datos_v3", bajar=lambda u: "", pausa=0)
    v3mod._COMPARTIDO.update(motor=m, t=1e18)
    mv.usar_motor(m)
    j1 = {"nombre_original": "Lewis Cook", "PR": 70.0, "lam_180": 1.0, "volatilidad": 5.0}
    j2 = {"nombre_original": "Aidan O Hara", "PR": 45.0, "lam_180": 0.5, "volatilidad": 5.0}
    st.session_state["vic_j1"] = 1.25
    st.session_state["vic_j2"] = 3.9
    c.render_apuestas_valor(j1, j2, "Lewis Cook", "Aidan O Hara")


def test_value_bets_usa_el_modelo_y_las_reglas_del_vigia():
    at = AppTest.from_function(_app_value_bets)
    at.run(timeout=90)
    assert not at.exception
    tarjetas = [m.value for m in at.markdown if "ap-card" in m.value and "<style" not in m.value]
    assert len(tarjetas) == 1 and "Gana Cook (favorito)" in tarjetas[0] and "5 €" in tarjetas[0]
    assert any("reglas del vigía" in x.value for x in at.caption)
    assert not at.button       # ya no hay botones para apuntar apuestas


def _app_pendientes():
    import recomendadas_ui as r
    r.es_admin = lambda: True
    filas = [
        {"id": "T1", "fecha": "2026-12-10", "hora": "13:30", "inicio": "2026-12-10 15:45",
         "partido": "A vs B + C vs D + E vs F", "regla": "TRIPLE", "mercado": "Combinada",
         "seleccion": "Gana A + Gana C + Gana E", "cuota": "1.95", "cuota_min": "1.40",
         "importe": "2.5", "resultado": "", "ids_doble": "P1,P2,P3"},
        {"id": "P1", "regla": "PATA", "partido": "A vs B", "seleccion": "Gana A (favorito)",
         "inicio": "2026-12-10 15:45", "cuota": "1.25", "importe": "0", "resultado": ""},
        {"id": "P2", "regla": "PATA", "partido": "C vs D", "seleccion": "Gana C (favorito)",
         "inicio": "2026-12-10 16:20", "cuota": "1.25", "importe": "0", "resultado": ""},
        {"id": "P3", "regla": "PATA", "partido": "E vs F", "seleccion": "Gana E (favorito)",
         "inicio": "2026-12-10 16:55", "cuota": "1.25", "importe": "0", "resultado": ""},
        {"id": "S1", "fecha": "2026-12-10", "hora": "14:44", "inicio": "2026-12-10 15:00",
         "partido": "G vs H", "regla": "FAVORITO", "mercado": "Ganador",
         "seleccion": "Gana G (favorito)", "cuota": "1.22", "cuota_min": "1.12", "importe": "5",
         "resultado": ""},
    ]
    r.cargar_recomendaciones = lambda: (filas, "")
    r.cargar_recomendaciones.clear = lambda: None
    r.render_recomendaciones()


def test_pendientes_en_tarjetas_con_un_partido_por_linea():
    at = AppTest.from_function(_app_pendientes)
    at.run(timeout=30)
    assert not at.exception
    textos = [m.value for m in at.markdown]
    i = textos.index("**15:00 · Favorito** · cuota **1,22** (aguanta hasta 1,12) · 5 €")
    assert textos[i + 1] == "- G vs H — Gana G (favorito)"
    j = textos.index("**15:45 · 🔗 Triple** · cuota **1,95** (aguanta hasta 1,40) · 2,5 €")
    assert textos[j + 1].splitlines() == ["- 15:45 · A vs B — Gana A @1,25",
                                          "- 16:20 · C vs D — Gana C @1,25",
                                          "- 16:55 · E vs F — Gana E @1,25"]
    assert i < j                                   # la que empieza antes, primero


def test_tablas_sin_none():
    import pandas as pd
    import recomendadas_ui as r
    from helpers import tabla_partidos_vista
    df = r._a_texto(pd.DataFrame({"Cuota": [1.3, None], "Beneficio (€)": [1.5, None],
                                  "Marcador": ["4-2", None]}))
    assert df["Cuota"].tolist() == ["1,30", ""] and df["Beneficio (€)"].tolist() == ["+1,50", ""]
    assert df["Marcador"].tolist() == ["4-2", ""]
    assert r._color_signo("+1,50").startswith("color: #15803d")
    assert r._color_signo("-5,00").startswith("color: #b91c1c")
    assert r._color_signo("+0,00") == "" and r._color_signo("—") == ""
    d1 = pd.DataFrame({"JUGADORES": ["A", "B"], "RESULTADO": [3, None], "MEDIA": ["71,26", None]})
    vista = tabla_partidos_vista(d1)
    assert vista["RESULTADO"].tolist() == ["3", "—"] and vista["MEDIA"].tolist() == ["71,26", "—"]
    assert vista.index.tolist() == d1.index.tolist()
