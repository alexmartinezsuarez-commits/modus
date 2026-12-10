"""
apuestas_ui.py - Seguimiento > «Apuestas con las reglas de ahora»: lo que
habrian apostado las reglas actuales del vigia (vigia/v3.py) en TODOS los
partidos con cuotas de Winamax guardadas desde el principio (pestana
cuotas_winamax: lecturas del boton «Modus value», de la app y del vigia),
con el modelo v3 calculado solo con los partidos anteriores a cada uno.
Incluye las dobles y triples de favoritos de cada dia, como las manda el
vigia: solo con patas cuyos jugadores ya han jugado sus partidos previos
de hoy. La regla «cuota
bajando» no se puede simular aqui: necesita la cuota de apertura, que no se
guardaba.

Tus apuestas apuntadas a mano ya no se usan: se pueden archivar (pasan a la
pestana 'alertas_archivo' del Sheet, no se pierden).
"""

import streamlit as st

from helpers import es_admin


def _simulacion():
    """(apuestas, detalle, error) con las reglas de ahora."""
    from alertas_ui import cargar_winamax
    from vigia.v3 import combinadas_simuladas, motor_compartido, simulacion_todas_v3
    wm, err = cargar_winamax()
    if wm is None:
        return None, None, err
    m = motor_compartido()
    if m is None:
        return None, None, "El modelo v3 no tiene historial de partidos."
    todas, detalle = simulacion_todas_v3(wm, m)
    return todas + combinadas_simuladas(todas, m.partidos_ordenados()), detalle, ""


def _archivar():
    """Boton para quitar tus apuestas apuntadas a mano (las archiva)."""
    from alertas_ui import archivar_alertas
    with st.expander("🗑️ Quitar mis apuestas apuntadas a mano"):
        st.markdown("Pasan de la pestaña **alertas** del Google Sheet a **alertas_archivo**: "
                    "dejan de contar en la app, pero no se pierden.")
        ok = st.checkbox("Sí, quítalas", key="apr_archivar_ok")
        if st.button("Quitar mis apuestas", key="apr_archivar", disabled=not ok):
            hecho, texto = archivar_alertas()
            (st.success if hecho else st.error)(texto)


def render_apuestas_ahora():
    st.caption("Lo que habrían apostado las reglas de ahora en todos los partidos con cuotas de "
               "Winamax guardadas desde el principio, con el modelo v3 calculado solo con los "
               "partidos anteriores a cada uno. Las apuestas que de verdad te manda el vigía "
               "están en la sección **Apuestas**.")
    if not es_admin():
        st.info("🔒 Las apuestas solo se ven en modo administrador.")
        return
    if st.button("🔄 Actualizar", key="apr_actualizar"):
        from alertas_ui import cargar_winamax
        cargar_winamax.clear()
        st.rerun()
    todas, detalle, err = _simulacion()
    if todas is None:
        st.warning(f"⚠️ {err}")
        return
    from recomendadas_ui import vista
    vista(todas, "apr", ayuda_beneficio="Con el importe de cada regla, solo los partidos ya jugados")
    st.caption("Sin la regla «cuota bajando»: necesita la cuota con la que abrió Winamax, que "
               "antes no se guardaba. De cada partido cuenta la última lectura con alguna apuesta.")
    from alertas_ui import _detalle_todas, _instalar_boton
    _detalle_todas(detalle, True, titulo="Qué partidos cuentan en el seguimiento",
                   nota="Cuentan los partidos con cuotas de Winamax guardadas (las que lee "
                        "el vigía y las del botón «Modus value»). El beneficio solo suma "
                        "los que ya tienen resultado.")
    _archivar()
    _instalar_boton()
