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
from datetime import datetime, timedelta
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


# ── Resultados al momento ────────────────────────────────────────────────
# El vigia apunta el resultado en la hoja cuando acaba el partido; mientras
# tanto (o si se le pasa) la app lo saca de la hoja de la jornada, con las
# mismas reglas que el vigia. No escribe nada: solo es para ensenarlo.

@st.cache_data(ttl=90, show_spinner=False)
def _partidos_jornada(jornada):
    import modelo.datos as md
    try:
        return md.partidos_de_jornada(md.descargar_lineas(jornada))
    except Exception:
        return []


def completar_resultados(filas, hoy, partidos_jornada=None):
    """Copia de las filas con el resultado, marcador y beneficio de las que
    aun no lo tienen y cuyo partido ya ha terminado (ultimos 7 dias); las
    combinadas, cuando lo tienen todas sus patas."""
    import json
    from vigia import reglas
    from vigia.nombres import mismo_jugador
    from vigia.registro import COMBINADAS, resultado_doble, seleccion
    import modelo.datos as md
    leer = partidos_jornada or _partidos_jornada
    filas = [dict(f) for f in filas]
    hace_7 = (hoy - timedelta(days=7)).isoformat()
    hechas = ("ganada", "perdida")
    for f in filas:
        if (f.get("resultado") in hechas or f.get("regla") in COMBINADAS
                or not f.get("seleccion_json") or str(f.get("fecha", "")) < hace_7):
            continue
        try:
            dia = datetime.fromisoformat(str(f["fecha"]))
        except (KeyError, ValueError):
            continue
        for j in ([f["jornada"]] if f.get("jornada") else md.jornadas_del_dia(dia)):
            real = None
            for cp in leer(j):
                if cp.get("estado") != "terminado":
                    continue
                if mismo_jugador(cp["j1"], f.get("j1", "")) and mismo_jugador(cp["j2"], f.get("j2", "")):
                    real = (cp["legs1"], cp["legs2"], cp["t180_1"], cp["t180_2"])
                elif mismo_jugador(cp["j1"], f.get("j2", "")) and mismo_jugador(cp["j2"], f.get("j1", "")):
                    real = (cp["legs2"], cp["legs1"], cp["t180_2"], cp["t180_1"])
                if real:
                    break
            if not real:
                continue
            try:
                ok = reglas.acierta(seleccion(f), *real)
            except (ValueError, TypeError, json.JSONDecodeError):
                ok = None
            if ok is not None:
                res = "ganada" if ok else "perdida"
                f.update(resultado=res, marcador=f"{real[0]}-{real[1]} · 180s {real[2]}-{real[3]}",
                         beneficio=round(beneficio_recomendacion(dict(f, resultado=res)), 2))
            break
    por_id = {str(f.get("id")): f for f in filas if f.get("id")}
    for f in filas:
        if f.get("regla") in COMBINADAS and f.get("resultado") not in hechas:
            res = resultado_doble(f, por_id)
            if res:
                f.update(resultado=res,
                         beneficio=round(beneficio_recomendacion(dict(f, resultado=res)), 2))
    return filas


def _leer_filas():
    """Filas de las recomendaciones, con los resultados al momento (o None
    si no se pueden ensenar: ya ha salido el aviso)."""
    if not es_admin():
        st.info("🔒 Las apuestas solo se ven en modo administrador.")
        return None
    filas, err = cargar_recomendaciones()
    if filas is None:
        st.warning(f"⚠️ {err}")
        return None
    return completar_resultados(filas, _hoy())


def _hoy():
    from zoneinfo import ZoneInfo
    return datetime.now(ZoneInfo("Europe/Madrid")).date()


# ── Pestaña Apuestas: las del dia, como boletos ─────────────────────────────

_CSS_BOLETOS = """
<style>
.mxb-resumen{display:flex;flex-wrap:wrap;align-items:flex-end;gap:.4rem 2.2rem;
  margin:.2rem 0 1.4rem;padding:1rem 1.25rem;border-radius:14px;background:#f6f7f9}
.mxb-kpi{display:flex;flex-direction:column;line-height:1.05}
.mxb-kpi b{font-size:2.35rem;font-weight:800;letter-spacing:-.02em;font-variant-numeric:tabular-nums}
.mxb-kpi span{font-size:.85rem;color:#5b6270;margin-top:.3rem}
.mxb-cuenta{display:flex;gap:.45rem;flex-wrap:wrap;margin-left:auto;align-self:center}
.mxb-cuenta span{font-size:.85rem;padding:.25rem .65rem;border-radius:999px;background:#fff;
  border:1.5px solid #d5d9e0;color:#3b4250}
.mxb-cuenta .g{border-color:#22a35a;color:#157a41}.mxb-cuenta .p{border-color:#e05252;color:#b42323}
.mxb-pos{color:#15803d}.mxb-neg{color:#c0262d}.mxb-cero{color:#3b4250}
.mxb-titulo{font-size:1.05rem;font-weight:700;color:#3b4250;margin:1.1rem 0 .55rem}
.mxb-lista{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:.85rem}
.mxb-boleto{position:relative;border:2px solid #cfd4dc;border-radius:14px;background:#fff;
  padding:.85rem 1rem .8rem 1.15rem;overflow:hidden}
.mxb-boleto:before{content:"";position:absolute;left:0;top:0;bottom:0;width:6px;background:#cfd4dc}
.mxb-boleto.ganada{border-color:#22a35a;background:#f4fbf6}.mxb-boleto.ganada:before{background:#22a35a}
.mxb-boleto.perdida{border-color:#e05252;background:#fdf5f5}.mxb-boleto.perdida:before{background:#e05252}
.mxb-cab{display:flex;gap:.5rem;align-items:center;font-size:.82rem;color:#5b6270}
.mxb-cab .hora{font-weight:700;color:#1f2430;font-variant-numeric:tabular-nums}
.mxb-cab .regla{padding:.08rem .5rem;border-radius:6px;background:#eef0f4;color:#3b4250}
.mxb-cab .imp{margin-left:auto;font-weight:700;color:#1f2430}
.mxb-ap{display:flex;align-items:baseline;justify-content:space-between;gap:.8rem;margin:.45rem 0 .15rem}
.mxb-ap .sel{font-size:1.32rem;font-weight:800;color:#1f2430;line-height:1.2}
.mxb-ap .cuota{font-size:1.9rem;font-weight:800;color:#1f2430;font-variant-numeric:tabular-nums;
  line-height:1}
.mxb-partido{font-size:.9rem;color:#5b6270}
.mxb-patas{list-style:none;margin:.5rem 0 0;padding:0}
.mxb-patas li{display:flex;align-items:baseline;gap:.5rem;padding:.32rem 0;border-top:1px dashed #d5d9e0;
  font-size:.92rem;color:#1f2430}
.mxb-patas .h{color:#5b6270;font-variant-numeric:tabular-nums;min-width:2.6rem}
.mxb-patas .c{margin-left:auto;font-variant-numeric:tabular-nums;font-weight:700}
.mxb-patas .e{width:1.1rem;text-align:center;font-weight:800}
.mxb-pie{display:flex;flex-wrap:wrap;align-items:center;gap:.4rem .9rem;margin-top:.6rem;font-size:.85rem;
  color:#5b6270}
.mxb-res{font-weight:800;font-size:1rem}
.mxb-btn{margin-left:auto;display:inline-block;padding:.42rem .9rem;border-radius:9px;background:#1f2430;
  color:#fff!important;text-decoration:none!important;font-weight:700;font-size:.88rem}
.mxb-btn:hover{background:#3b4250}
.mxb-btn.peq{padding:.15rem .5rem;font-size:.78rem;border-radius:6px}
.mxb-btns{margin-left:auto;display:inline-flex;gap:.4rem}.mxb-btns .mxb-btn{margin-left:0}
.mxb-btn.sec{background:#fff;color:#1f2430!important;border:1.5px solid #1f2430}
.mxb-btn.sec:hover{background:#eef0f4}
.mxb-vacio{padding:1.4rem 1.25rem;border-radius:14px;border:2px dashed #d5d9e0;color:#5b6270}
@media (max-width:640px){.mxb-kpi b{font-size:1.9rem}.mxb-cuenta{margin-left:0}}
</style>
"""


def _esc(x):
    import html
    return html.escape(str(x or ""))


def _cuota_txt(x):
    return _num_es(num(x), "{:.2f}") if num(x) else ""


def _sin_tipo(sel):
    """'Gana Leigh (favorito)' -> 'Gana Leigh' (la regla ya sale aparte)."""
    import re
    return re.sub(r"\s*\([^)]*\)\s*$", "", str(sel or "")).strip()


def _empezado(f, ahora_txt):
    return bool(f.get("inicio")) and str(f.get("inicio")) <= ahora_txt


def _botones_html(f, peq=False):
    """Botones de Winamax de una apuesta: la web del partido y, si hay ids de
    Winamax, la app con la apuesta ya en el boleto."""
    from vigia.boton import enlace_boleto_app, enlace_web_winamax
    clase = "mxb-btn peq" if peq else "mxb-btn"
    web = enlace_web_winamax(f.get("match_id"))
    app = enlace_boleto_app(f.get("match_id"), f.get("wm"))
    html_ = ""
    if app:
        html_ += f'<a class="{clase}" href="{_esc(app)}">{"App" if peq else "Al boleto (app)"}</a>'
    html_ += (f'<a class="{clase} sec" target="_blank" href="{_esc(web)}">'
              f'{"Web" if peq else "Abrir en Winamax"}</a>')
    return f'<span class="mxb-btns">{html_}</span>'


def _boleto(f, por_id, ahora_txt):
    """HTML de una apuesta como boleto: borde verde (ganada), rojo
    (perdida) o gris (sin jugar)."""
    from vigia.boton import enlace_boleto_app, enlace_web_winamax
    from vigia.registro import COMBINADAS
    res = f.get("resultado") if f.get("resultado") in ("ganada", "perdida") else ""
    imp = num(f.get("importe"))
    cab = (f'<div class="mxb-cab"><span class="hora">{_esc(_hhmm(f.get("inicio")) or "—")}</span>'
           f'<span class="regla">{_esc(_nombre_regla(f.get("regla")))}</span>'
           f'<span class="imp">{_num_es(imp, "{:g}")} €</span></div>' if imp else
           f'<div class="mxb-cab"><span class="hora">{_esc(_hhmm(f.get("inicio")) or "—")}</span>'
           f'<span class="regla">{_esc(_nombre_regla(f.get("regla")))}</span></div>')
    patas_html = ""
    if f.get("regla") in COMBINADAS:
        ids = [x for x in str(f.get("ids_doble") or "").split(",") if x]
        patas = [por_id[i] for i in ids if i in por_id]
        if len(patas) == len(ids) and patas:
            filas_p = []
            for p in patas:
                estado = {"ganada": '<span class="mxb-pos">✓</span>',
                          "perdida": '<span class="mxb-neg">✗</span>'}.get(
                    p.get("resultado"), '<span class="mxb-cero">○</span>')
                boton = ""
                if not res and not _empezado(p, ahora_txt) and p.get("match_id"):
                    boton = _botones_html(p, peq=True)
                filas_p.append(f'<li><span class="e">{estado}</span><span class="h">'
                               f'{_esc(_hhmm(p.get("inicio")))}</span><span>'
                               f'{_esc(_sin_tipo(p.get("seleccion")))}</span>'
                               f'<span class="c">{_cuota_txt(p.get("cuota"))}</span>{boton}</li>')
            patas_html = f'<ul class="mxb-patas">{"".join(filas_p)}</ul>'
        else:
            patas_html = "<ul class=\"mxb-patas\">" + "".join(
                f"<li><span>{_esc(x)}</span></li>" for x in _patas(f, por_id)) + "</ul>"
        nombres = " + ".join(_sin_tipo(x).replace("Gana ", "")
                             for x in str(f.get("seleccion") or "").split(" + "))
        apuesta = (f'<div class="mxb-ap"><span class="sel">{_esc(nombres)}</span>'
                   f'<span class="cuota">{_cuota_txt(f.get("cuota"))}</span></div>')
        partido = ""
    else:
        apuesta = (f'<div class="mxb-ap"><span class="sel">{_esc(_sin_tipo(f.get("seleccion")))}'
                   f'</span><span class="cuota">{_cuota_txt(f.get("cuota"))}</span></div>')
        partido = f'<div class="mxb-partido">{_esc(str(f.get("partido") or "").replace(" vs ", " – "))}</div>'
    if res:
        ben = num(f.get("beneficio"))
        clase = "mxb-pos" if res == "ganada" else "mxb-neg"
        marc = str(f.get("marcador") or "").split(" · ")[0]
        pie = (f'<div class="mxb-pie"><span class="mxb-res {clase}">'
               f'{"Ganada" if res == "ganada" else "Perdida"} '
               f'{_num_es(ben, "{:+.2f}") + " €" if ben is not None else ""}</span>'
               + (f'<span>{_esc(marc)}</span>' if marc else "") + '</div>')
    else:
        trozos = []
        if _empezado(f, ahora_txt):
            trozos.append("<span>En juego: falta el resultado</span>")
        else:
            minima = num(f.get("cuota_min"))
            if minima and minima < (num(f.get("cuota")) or 0):
                trozos.append(f"<span>Vale si la cuota es {_num_es(minima, '{:.2f}')} o más</span>")
            if f.get("regla") not in COMBINADAS and f.get("match_id"):
                trozos.append(_botones_html(f))
        pie = f'<div class="mxb-pie">{"".join(trozos)}</div>' if trozos else ""
    return (f'<article class="mxb-boleto {res}">{cab}{apuesta}{partido}{patas_html}{pie}</article>')


def _resumen_dia(dia_filas):
    jugadas = [f for f in dia_filas if f.get("resultado") in ("ganada", "perdida")]
    ganadas = sum(1 for f in jugadas if f.get("resultado") == "ganada")
    apostado = sum(num(f.get("importe")) or 0 for f in jugadas)
    beneficio = sum(num(f.get("beneficio")) or 0 for f in jugadas)
    roi = beneficio / apostado if apostado else None
    clase = "mxb-pos" if beneficio > 0.005 else ("mxb-neg" if beneficio < -0.005 else "mxb-cero")
    pendientes = len(dia_filas) - len(jugadas)
    cuenta = []
    if ganadas:
        cuenta.append(f'<span class="g">{ganadas} ganada{"s" if ganadas != 1 else ""}</span>')
    if len(jugadas) - ganadas:
        n = len(jugadas) - ganadas
        cuenta.append(f'<span class="p">{n} perdida{"s" if n != 1 else ""}</span>')
    if pendientes:
        cuenta.append(f'<span>{pendientes} por jugar</span>')
    return (f'<div class="mxb-resumen"><div class="mxb-kpi"><b class="{clase}">'
            f'{_num_es(beneficio, "{:+.2f}")} €</b><span>Beneficio del día</span></div>'
            f'<div class="mxb-kpi"><b class="{clase if roi is not None else "mxb-cero"}">'
            f'{_num_es(roi * 100, "{:+.1f}") + " %" if roi is not None else "—"}</b>'
            f'<span>ROI de {_num_es(apostado, "{:g}")} € apostados</span></div>'
            f'<div class="mxb-cuenta">{"".join(cuenta)}</div></div>')


_DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
_MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
          "septiembre", "octubre", "noviembre", "diciembre"]


def _dia_largo(d):
    return f"{_DIAS[d.weekday()]} {d.day} de {_MESES[d.month - 1]}"


def render_recomendaciones():
    """Pestaña Apuestas: las apuestas que ha mandado el vigía un día, como
    boletos (por jugar arriba; ganadas en verde y perdidas en rojo)."""
    filas = _leer_filas()
    if filas is None:
        return
    from datetime import date as _date
    por_id = {str(f.get("id")): f for f in filas if f.get("id")}
    visibles = [f for f in filas if f.get("regla") != REGLA_PATA]
    hoy = _hoy()
    dias = sorted({str(f.get("fecha")) for f in visibles if f.get("fecha")})
    if "apu_dia" not in st.session_state:
        st.session_state["apu_dia"] = hoy
    c1, c2 = st.columns([3, 1], vertical_alignment="bottom")
    dia = c1.date_input("Día", key="apu_dia", format="DD/MM/YYYY", max_value=hoy)
    if c2.button("🔄 Actualizar", key="rec_actualizar", use_container_width=True):
        cargar_recomendaciones.clear()
        _partidos_jornada.clear()
        st.rerun()
    st.markdown(_CSS_BOLETOS, unsafe_allow_html=True)
    del_dia = [f for f in visibles if str(f.get("fecha")) == dia.isoformat()]
    if not del_dia:
        anteriores = [d for d in dias if d < dia.isoformat()]
        texto = ("Hoy el vigía aún no ha mandado ningún aviso: llegan unos minutos antes de "
                 "cada partido." if dia == hoy else f"El {_dia_largo(dia)} no hubo avisos.")
        st.markdown(f'<div class="mxb-vacio">{texto}</div>', unsafe_allow_html=True)
        if anteriores:
            ult = _date.fromisoformat(anteriores[-1])
            st.button(f"Ver el {_dia_largo(ult)}", key="apu_ultimo",
                      on_click=lambda: st.session_state.update(apu_dia=ult))
        return
    ahora_txt = datetime.now(__import__("zoneinfo").ZoneInfo("Europe/Madrid")).strftime("%Y-%m-%d %H:%M")
    st.markdown(_resumen_dia(del_dia), unsafe_allow_html=True)
    pend = sorted((f for f in del_dia if f.get("resultado") not in ("ganada", "perdida")),
                  key=lambda f: str(f.get("inicio") or "9"))
    jugadas = sorted((f for f in del_dia if f.get("resultado") in ("ganada", "perdida")),
                     key=lambda f: str(f.get("inicio") or ""), reverse=True)
    if pend:
        st.markdown('<div class="mxb-titulo">Por jugar</div><div class="mxb-lista">'
                    + "".join(_boleto(f, por_id, ahora_txt) for f in pend) + "</div>",
                    unsafe_allow_html=True)
    if jugadas:
        st.markdown('<div class="mxb-titulo">Jugadas</div><div class="mxb-lista">'
                    + "".join(_boleto(f, por_id, ahora_txt) for f in jugadas) + "</div>",
                    unsafe_allow_html=True)
    st.caption("El resultado sale en cuanto el partido termina en la hoja de la jornada. "
               "Las estadísticas de todos los días están en Seguimiento → Avisos del vigía.")


def render_seguimiento_avisos():
    """Seguimiento → Avisos del vigía: todas las apuestas de los avisos, por
    regla, beneficio acumulado y tabla."""
    st.caption("Las apuestas que te ha recomendado el vigía en sus avisos, con todos sus datos.")
    if st.button("🔄 Actualizar", key="rec_seg_actualizar"):
        cargar_recomendaciones.clear()
        _partidos_jornada.clear()
        st.rerun()
    filas = _leer_filas()
    if filas is None:
        return
    if not filas:
        st.info("Todavía no hay recomendaciones guardadas: aparecerán aquí con el próximo aviso.")
        return
    vista(filas, "rec")
