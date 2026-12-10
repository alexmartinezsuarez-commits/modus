"""
recomendadas_ui.py - Pestana 'Recomendadas': cada apuesta que el vigia te
ha recomendado en un aviso (reglas de dic 2026, vigia/v3.py), con todos sus
datos y su resultado.

Las filas viven en la pestana 'recomendaciones' del Google Sheet de
predicciones: las escribe el vigia al avisar (y apunta el resultado cuando
acaba el partido). Aqui solo se leen, con cache de 2 min y boton
Actualizar, para no gastar el cupo de lecturas de Google (el vigia y la app
comparten el mismo). Solo en modo administrador, como 'Apuestas'.
"""

import pandas as pd
import streamlit as st

from helpers import es_admin
from vigia.registro import (HOJA_RECOMENDACIONES, NOMBRES_REGLA, REGLA_PATA,
                            beneficio_recomendacion, filas_a_dicts, num,
                            resumen_recomendaciones)

ORDEN_REGLAS = ["FAVORITO", "TRIPLE", "DOBLE", "MOVIMIENTO", "NO_FAV", "HCAP", "MAS180"]


@st.cache_data(ttl=120, show_spinner=False)
def cargar_recomendaciones():
    """Filas de 'recomendaciones' (o (None, error))."""
    try:
        from config import SHEET_ID_PREDICCIONES
        from predicciones import _conectar_gsheets
    except Exception as e:
        return None, f"No se pudo cargar la conexion con Google: {e}"
    cliente, err = _conectar_gsheets()
    if cliente is None:
        return None, err
    try:
        ws = cliente.open_by_key(SHEET_ID_PREDICCIONES).worksheet(HOJA_RECOMENDACIONES)
    except Exception as e:
        if "429" in str(e) or "Quota" in str(e):
            return None, "Google Sheets va justo de cupo ahora mismo: pulsa Actualizar en un minuto."
        return None, ("Todavía no hay recomendaciones guardadas: el vigía crea la pestaña "
                      "al arrancar y apunta cada apuesta que te avisa.")
    try:
        return filas_a_dicts(ws.get_all_values()), ""
    except Exception as e:
        if "429" in str(e) or "Quota" in str(e):
            return None, "Google Sheets va justo de cupo ahora mismo: pulsa Actualizar en un minuto."
        return None, f"Error leyendo las recomendaciones: {e}"


def _eur(v):
    t = f"{v:+.2f}" if v else "0"
    return t.replace(".", ",") + " €"


def _pct(v):
    return "—" if v is None else f"{v * 100:+.1f} %".replace(".", ",")


def _nombre_regla(r):
    return NOMBRES_REGLA.get(r, r or "?")


def _num_es(x, fmt):
    """Numero formateado con coma decimal ("" si no hay)."""
    if x is None or x != x:
        return ""
    return fmt.format(x).replace(".", ",")


def _color_signo(v):
    """Verde si el texto empieza por + (y no es cero), rojo si por -."""
    t = str(v or "").strip()
    if t.startswith("+") and t.strip("+0,. %€"):
        return "color: #15803d; font-weight: 600"
    if t.startswith("-") or t.startswith("−"):
        return "color: #b91c1c; font-weight: 600"
    return ""


def _tabla_reglas(res):
    filas = []
    for r in ORDEN_REGLAS + sorted(k for k in res if k not in ORDEN_REGLAS and k != "TOTAL"):
        if r not in res:
            continue
        g = res[r]
        jugadas = g.get("liquidadas", 0)
        filas.append({"Regla": _nombre_regla(r), "Apuestas": g["n"], "Pendientes": g["pendientes"],
                      "Acierto": _num_es(None if g["acierto"] is None else g["acierto"] * 100,
                                         "{:.0f} %") or "—",
                      "Cuota media": _num_es(g["cuota_media"], "{:.2f}") or "—",
                      "Apostado (€)": _num_es(g["apostado"], "{:.2f}"),
                      "Beneficio (€)": _num_es(g["beneficio"], "{:+.2f}") if jugadas else "—",
                      "ROI": _num_es(None if g["roi"] is None else g["roi"] * 100, "{:+.1f} %") or "—"})
    df = pd.DataFrame(filas)
    st.dataframe(_map(df.style, _color_signo, ["Beneficio (€)", "ROI"]),
                 hide_index=True, use_container_width=True)


def _evolucion(filas):
    liq = [f for f in filas if f.get("resultado") in ("ganada", "perdida") and num(f.get("importe")) > 0]
    if not liq:
        return
    df = pd.DataFrame([{"fecha": f.get("fecha"), "regla": _nombre_regla(f.get("regla")),
                        "b": beneficio_recomendacion(f)} for f in liq])
    evol = df.pivot_table(index="fecha", columns="regla", values="b", aggfunc="sum").fillna(0)
    evol = evol.sort_index().cumsum()
    evol["Total"] = evol.sum(axis=1)
    st.markdown("**Beneficio acumulado (€)**")
    st.line_chart(evol, height=260)


def _df(filas):
    out = []
    for f in filas:
        res = f.get("resultado") or ""
        out.append({
            "Fecha": f.get("fecha"), "Aviso": f.get("hora"),
            "Partido (hora)": str(f.get("inicio") or "")[11:16],
            "Partido": f.get("partido"), "Regla": _nombre_regla(f.get("regla")),
            "Mercado": f.get("mercado"), "Apuesta": f.get("seleccion"),
            "Cuota": num(f.get("cuota")) or None,
            "Aguanta hasta": num(f.get("cuota_min")) or None,
            "Cuota apertura": num(f.get("cuota_apertura")) or None,
            "Prob. modelo": (num(f.get("p_modelo")) * 100) or None,
            "Prob. Winamax": (num(f.get("p_winamax")) * 100) or None,
            "Edge": num(f.get("edge")) * 100 if str(f.get("edge", "")).strip() else None,
            "Importe (€)": num(f.get("importe")),
            "Resultado": {"ganada": "✅ ganada", "perdida": "❌ perdida"}.get(res, "⏳ pendiente"),
            "Marcador": f.get("marcador"),
            "Beneficio (€)": beneficio_recomendacion(f) if res in ("ganada", "perdida") else None,
            "Semana": f.get("semana"), "Jornada": f.get("jornada"), "Nº": f.get("n_partido"),
            "Nivel J1": num(f.get("nivel_j1")) or None, "Nivel J2": num(f.get("nivel_j2")) or None,
            "Dif. Elo": num(f.get("dif_elo")) if str(f.get("dif_elo", "")).strip() else None,
            "Partidos J1": f.get("partidos_j1"), "Partidos J2": f.get("partidos_j2"),
            "Origen": f.get("origen"), "id": f.get("id"),
        })
    df = pd.DataFrame(out)
    return df.iloc[::-1] if len(df) else df


VERDE, ROJO = "rgba(34,197,94,0.16)", "rgba(239,68,68,0.14)"
FORMATOS = {"Cuota": "{:.2f}", "Aguanta hasta": "{:.2f}", "Cuota apertura": "{:.2f}",
            "Prob. modelo": "{:.0f} %", "Prob. Winamax": "{:.0f} %", "Edge": "{:+.0f} %",
            "Importe (€)": "{:.2f}", "Beneficio (€)": "{:+.2f}", "Nivel J1": "{:.1f}",
            "Nivel J2": "{:.1f}", "Dif. Elo": "{:+.0f}"}
AYUDAS = {"Aguanta hasta": "Cuota más baja a la que la apuesta aún cumple su regla",
          "Cuota apertura": "Cuota con la que Winamax abrió el partido (regla «cuota bajando»)",
          "Prob. modelo": "Modelo v3 (en 'no favorito', mezcla con Winamax)",
          "Prob. Winamax": "La de Winamax sin su margen",
          "Edge": "Prob. del modelo × cuota − 1", "Nivel J1": "Media de 3 dardos del modelo v3",
          "Dif. Elo": "Elo de legs J1 − J2"}


def _a_texto(df):
    """Las columnas numericas, ya formateadas como texto: las celdas vacias
    salen en blanco (Streamlit pinta «None» en las numericas vacias)."""
    df = df.copy()
    for c, fmt in FORMATOS.items():
        if c in df.columns:
            df[c] = [_num_es(v, fmt) for v in df[c]]
    for c in df.columns:
        if c not in FORMATOS and not pd.api.types.is_numeric_dtype(df[c]):
            df[c] = df[c].astype(object).where(df[c].notna(), "")
    return df


def _map(sty, f, columnas):
    """Styler.map (pandas >= 2.1) o applymap (antes)."""
    return (sty.map if hasattr(sty, "map") else sty.applymap)(f, subset=columnas)


def _estilo(df):
    """Filas ganadas en verde y perdidas en rojo (y el beneficio con su
    color), con los numeros ya formateados."""
    def fila(r):
        res = str(r.get("Resultado", ""))
        fondo = VERDE if "ganada" in res else ROJO if "perdida" in res else ""
        return [f"background-color: {fondo}" if fondo else ""] * len(r)

    df = _a_texto(df)
    sty = df.style.apply(fila, axis=1)
    if "Beneficio (€)" in df.columns:
        sty = _map(sty, _color_signo, ["Beneficio (€)"])
    return sty


def _tabla(filas, key):
    df = _df(filas)
    if df.empty:
        st.info("Nada con estos filtros.")
        return
    st.dataframe(_estilo(df), hide_index=True, use_container_width=True,
                 column_config={c: st.column_config.TextColumn(help=h)
                                for c, h in AYUDAS.items() if c in df.columns})


def _hhmm(t):
    return str(t or "")[11:16]


def _patas(f, por_id):
    """Una linea por partido de la apuesta: las patas de una doble o triple
    (por sus ids o, si no estan, partiendo el texto) o el propio partido."""
    ids = [x for x in str(f.get("ids_doble") or "").split(",") if x]
    if len(ids) > 1 and all(i in por_id for i in ids):
        out = []
        for p in (por_id[i] for i in ids):
            hora = _hhmm(p.get("inicio"))
            cuota = num(p.get("cuota"))
            out.append(f"{hora + ' · ' if hora else ''}{p.get('partido')} — "
                       f"{_sin_etiqueta(p.get('seleccion'))}"
                       + (f" @{_num_es(cuota, '{:.2f}')}" if cuota else ""))
        return out
    partidos = str(f.get("partido") or "").split(" + ")
    sels = str(f.get("seleccion") or "").split(" + ")
    if len(partidos) > 1 and len(partidos) == len(sels):
        return [f"{pa} — {se}" for pa, se in zip(partidos, sels)]
    return [f"{f.get('partido')} — {f.get('seleccion')}"]


def _sin_etiqueta(sel):
    return str(sel or "").replace(" (favorito)", "")


def _tarjetas_pendientes(pend, por_id):
    """Las apuestas sin resultado, de la que empieza antes a la ultima, como
    tarjetas (se leen bien en el movil): una linea por partido."""
    for f in sorted(pend, key=lambda f: (str(f.get("inicio") or "9"), str(f.get("hora") or ""))):
        cuota, minima, imp = num(f.get("cuota")), num(f.get("cuota_min")), num(f.get("importe"))
        cab = f"**{_hhmm(f.get('inicio')) or '—'} · {_nombre_regla(f.get('regla'))}**"
        if cuota:
            cab += f" · cuota **{_num_es(cuota, '{:.2f}')}**"
            if minima and minima < cuota:
                cab += f" (aguanta hasta {_num_es(minima, '{:.2f}')})"
        if imp:
            cab += f" · {_num_es(imp, '{:g}')} €"
        with st.container(border=True):
            st.markdown(cab)
            st.markdown("\n".join(f"- {linea}" for linea in _patas(f, por_id)))
            aviso = " a las ".join(x for x in (str(f.get("fecha") or ""), str(f.get("hora") or "")) if x)
            if aviso:
                st.caption(f"Aviso del {aviso}")


def vista(filas, key, ayuda_beneficio="Con el importe de cada aviso, solo las ya jugadas"):
    """Filtros, resumen, pendientes, por regla, beneficio acumulado y tabla
    de unas apuestas con la forma de 'recomendaciones' (tambien sirve para
    la simulacion con las reglas de ahora). key: prefijo de los widgets."""
    # Las patas de las combinadas (importe 0) solo sirven para liquidarlas
    # (y para enseñar a que hora es cada partido de una combinada)
    por_id = {str(f.get("id")): f for f in filas if f.get("id")}
    filas = [f for f in filas if f.get("regla") != REGLA_PATA]
    if not filas:
        st.info("Todavía no hay apuestas.")
        return
    reglas = [r for r in ORDEN_REGLAS if any(f.get("regla") == r for f in filas)]
    c1, c2 = st.columns([3, 2])
    elegidas = c1.multiselect("Reglas", reglas, default=reglas, format_func=_nombre_regla,
                              key=f"{key}_reglas")
    fechas = sorted({str(f.get("fecha")) for f in filas if f.get("fecha")})
    desde = c2.selectbox("Desde", fechas, index=0, key=f"{key}_desde") if fechas else None
    vistas = [f for f in filas if f.get("regla") in elegidas
              and (desde is None or str(f.get("fecha")) >= desde)]

    res = resumen_recomendaciones(vistas)
    tot = res.get("TOTAL", {"n": 0, "liquidadas": 0, "ganadas": 0, "pendientes": 0,
                            "apostado": 0.0, "beneficio": 0.0, "roi": None, "acierto": None})
    a, b, c, d = st.columns(4)
    a.metric("Beneficio", _eur(tot["beneficio"]), help=ayuda_beneficio)
    b.metric("ROI", _pct(tot["roi"]))
    c.metric("Acierto", "—" if tot["acierto"] is None else f"{tot['acierto'] * 100:.0f} %",
             help=f"{tot['ganadas']} de {tot['liquidadas']} jugadas")
    d.metric("Apuestas", tot["n"], help=f"{tot['pendientes']} sin resultado todavía")

    pend = [f for f in vistas if f.get("resultado") not in ("ganada", "perdida")]
    if pend:
        st.subheader(f"⏳ Pendientes ({len(pend)})")
        _tarjetas_pendientes(pend, por_id)

    st.subheader("Por regla")
    _tabla_reglas(res)
    _evolucion(vistas)
    st.subheader("Todas")
    _tabla(vistas, f"{key}_tabla_todas")
    if any(f.get("origen") == "reconstruida" for f in vistas):
        st.caption("«Reconstruida» = avisos de antes de existir esta pestaña (desde el 8 de "
                   "diciembre), sacados de las cuotas que leyó el propio vigía.")
    st.caption("🧪 = reglas de prueba (2,5 €): salieron en positivo en los datos, pero con pocas "
               "apuestas. «Favorito» (5 €) es la única validada con partidos que el modelo no había visto. "
               "Las dobles y triples (2,5 €) juntan favoritos: multiplican esa ventaja. «Cuota "
               "bajando» (2,5 €) sigue al dinero: ganador o hándicap ±1,5 cuya cuota ha bajado "
               "desde la apertura.")


def render_recomendaciones():
    st.caption("Las apuestas que te recomienda el vigía en sus avisos, con todos sus datos. "
               "El resultado lo apunta el vigía cuando acaba el partido. Se actualiza al pulsar "
               "**Actualizar** (o solo, cada 2 minutos como mucho).")
    if not es_admin():
        st.info("🔒 Las apuestas solo se ven en modo administrador.")
        return
    if st.button("🔄 Actualizar", key="rec_actualizar"):
        cargar_recomendaciones.clear()
        st.rerun()
    filas, err = cargar_recomendaciones()
    if filas is None:
        st.warning(f"⚠️ {err}")
        return
    if not filas:
        st.info("Todavía no hay recomendaciones guardadas: aparecerán aquí con el próximo aviso.")
        return
    vista(filas, "rec")
