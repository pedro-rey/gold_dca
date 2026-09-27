"""
Analizador DCA Oro v2 — Backtest del sistema REAL del monitor
==============================================================
Compara, sobre el histórico real del oro en EUR:

  A) SCORE     → la misma lógica que gold_dca_monitor.py (caída N días + puntuación 0-19,
                 lingotes completos de 1 oz: 1 oz con score ≥7, 2 oz con score ≥14)
  B) CAÍDAS    → la regla simple anterior (caída 3/5/8% → 300/500/1000 €)
  C) DCA MES   → mismo capital que A, repartido a partes iguales el primer día de cada mes
  E) VENTANA   → mismo importe mensual que C, pero compra el primer día del mes con señal;
                 si no hay señal, el día 25 (--dia-limite). Es el modo DCA del monitor.
  D) HÍBRIDA   → el DCA mensual de C + las onzas extra que compraría A en cada señal del score.
                 Si las compras extra son buenas, D debe tener MENOR coste medio que C.

Además mide el TIMING de cada estrategia: cuánto más barato (o caro) compra cada una respecto
al precio medio de ese mismo mes. Así se separa "elige bien el día" de "llega tarde en tendencia".

Todo en euros con EURUSD histórico diario, prima de compra y spread de recompra.
La métrica justa para comparar es el COSTE MEDIO €/oz (independiente del capital).

Limitaciones (léelas antes de sacar conclusiones):
  - Precio de cierre diario de GC=F (futuro), no intradía ni spot; el monitor mira cada hora.
  - RSI semanal: se usa la última semana CERRADA (sin mirar al futuro).
  - Soportes: solo dinámicos (los manuales de CONFIG se eligieron a posteriori → sesgo).
  - Sin parte física (tiendas/consistencia) ni Claude: solo la señal técnica.
  - Pocas operaciones = mucho ruido. Un único periodo alcista no valida nada.

Uso:
    python gold_dca_analyzer.py            # últimos 2 años
    python gold_dca_analyzer.py --anios 4
"""

import argparse
import os
from datetime import datetime

import matplotlib
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import yfinance as yf

from gold_dca_monitor import CONFIG as MONITOR_CONFIG, GoldDCAMonitorV2

CSV_DIR = "csv"
LOG_FILE = os.path.join(CSV_DIR, "registro_dca_oro_v2.csv")
ONZA_G = 31.1035

PARAMS = {
    "prima_compra_pct": 4.0,        # prima media pagada sobre spot al comprar 1 oz
    "spread_recompra_pct": 1.5,     # la tienda te recompra a spot - X%
    "cooldown_dias": 5,
    "dia_limite": 25,               # estrategia E: si no hay señal en el mes, compra este día             # tras una compra, sesiones mínimas hasta la siguiente (A y B)
    "warmup": 260,                  # velas previas necesarias para EMA200 etc.
    # Estrategia B (regla simple anterior)
    "b_umbrales": [(8.0, 1000), (5.0, 500), (3.0, 300)],
}


# ──────────────────────────────────────────────────────────
# DATOS
# ──────────────────────────────────────────────────────────
def _hist(ticker, period):
    df = yf.Ticker(ticker).history(period=period, interval="1d")
    df.index = pd.to_datetime(df.index).tz_localize(None).normalize()
    return df[~df.index.duplicated(keep="last")]


def cargar_datos(anios):
    period = f"{anios + 2}y"  # +2 años de calentamiento para EMA200/semanal
    oro = _hist("GC=F", period)
    eurusd = _hist("EURUSD=X", period)["Close"]
    dxy = _hist("DX-Y.NYB", period)["Close"]
    return oro, eurusd, dxy


# ──────────────────────────────────────────────────────────
# ESTRATEGIAS
# ──────────────────────────────────────────────────────────
def rsi_semanal_cerrado(oro, monitor):
    """RSI semanal de semanas cerradas, indexado por fecha de cierre de semana."""
    w = oro.resample("W-FRI").agg({"Open": "first", "High": "max", "Low": "min",
                                   "Close": "last", "Volume": "sum"}).dropna()
    return monitor.calcular_indicadores(w)


def simular_score(oro, eurusd_d, dxy_d, inicio, monitor, p):
    cfg = monitor.cfg
    n = cfg["ventana_caida"]
    ind = monitor.calcular_indicadores(oro)
    w_ind = rsi_semanal_cerrado(oro, monitor)

    compras, scores = [], []
    ultimo_idx = -10**9
    fechas = ind.index
    for i in range(max(p["warmup"], n + 1), len(ind)):
        fecha = fechas[i]
        if fecha < inicio:
            continue
        precio = float(ind["Close"].iloc[i])
        caida = (precio - float(ind["Close"].iloc[i - n - 1])) / float(ind["Close"].iloc[i - n - 1]) * 100

        # Soportes dinámicos solo con datos hasta hoy
        sop, res = monitor.calcular_niveles_dinamicos(oro.iloc[: i + 1], precio)
        monitor.soportes_actuales, monitor.resistencias_actuales = sop, res

        # RSI semanal: última semana cerrada ANTES de hoy
        w_hasta = w_ind[w_ind.index < fecha]
        dxy_hoy, dxy_prev = dxy_d.iloc[i], dxy_d.iloc[i - 4]
        dxy_bajando = None if (pd.isna(dxy_hoy) or pd.isna(dxy_prev)) else bool(dxy_hoy < dxy_prev)

        score, _ = monitor.calcular_puntuacion(ind.iloc[: i + 1], w_hasta if len(w_hasta) else None, dxy_bajando)
        scores.append({"fecha": fecha, "score": score, "caida": caida})

        if caida > -cfg["umbral_minimo"] or score < cfg.get("score_min_compra_1oz", 7):
            continue
        if i - ultimo_idx < p["cooldown_dias"]:
            continue
        onzas = int(cfg.get("onzas_max_maxima", 2)) if score >= 14 else 1
        spot_eur = precio / eurusd_d.iloc[i]
        coste_oz = spot_eur * (1 + p["prima_compra_pct"] / 100)
        compras.append({"fecha": fecha, "spot_eur": spot_eur, "onzas": onzas,
                        "importe": coste_oz * onzas, "score": score, "caida": caida})
        ultimo_idx = i
    return pd.DataFrame(compras), pd.DataFrame(scores)


def simular_caidas(oro, eurusd_d, inicio, p, ventana=5):
    compras = []
    ultimo_idx = -10**9
    close = oro["Close"]
    for i in range(ventana + 1, len(oro)):
        fecha = oro.index[i]
        if fecha < inicio:
            continue
        caida = (close.iloc[i] - close.iloc[i - ventana]) / close.iloc[i - ventana] * 100
        if i - ultimo_idx < p["cooldown_dias"]:
            continue
        for umbral, importe in p["b_umbrales"]:
            if caida <= -umbral:
                spot_eur = close.iloc[i] / eurusd_d.iloc[i]
                coste_oz = spot_eur * (1 + p["prima_compra_pct"] / 100)
                compras.append({"fecha": fecha, "spot_eur": spot_eur, "onzas": importe / coste_oz,
                                "importe": importe, "caida": caida})
                ultimo_idx = i
                break
    return pd.DataFrame(compras)


def simular_dca_mensual(oro, eurusd_d, inicio, capital_total, p):
    df = oro[oro.index >= inicio]
    primeros = df.groupby([df.index.year, df.index.month]).head(1).index
    if len(primeros) == 0 or capital_total <= 0:
        return pd.DataFrame()
    importe = capital_total / len(primeros)
    compras = []
    for fecha in primeros:
        spot_eur = oro.loc[fecha, "Close"] / eurusd_d.loc[fecha]
        coste_oz = spot_eur * (1 + p["prima_compra_pct"] / 100)
        compras.append({"fecha": fecha, "spot_eur": spot_eur, "onzas": importe / coste_oz, "importe": importe})
    return pd.DataFrame(compras)


def simular_dca_ventana(oro, eurusd_d, inicio, capital_total, scores, cfg, p):
    """E = mismo importe mensual que C, pero dentro de cada mes compra el PRIMER día con señal
    (caída ≥ umbral y score ≥ mínimo). Si no hay señal, compra el primer día hábil ≥ dia_limite."""
    df = oro[oro.index >= inicio]
    meses = df.groupby([df.index.year, df.index.month])
    if meses.ngroups == 0 or capital_total <= 0:
        return pd.DataFrame()
    importe = capital_total / meses.ngroups
    sc = scores.set_index("fecha") if scores is not None and not scores.empty else pd.DataFrame()
    score_min = cfg.get("score_min_compra_1oz", 7)
    compras = []
    for (_, _), grupo in meses:
        fecha_compra, motivo = None, "límite"
        for f in grupo.index:
            if f in sc.index:
                r = sc.loc[f]
                if r["caida"] <= -cfg["umbral_minimo"] and r["score"] >= score_min:
                    fecha_compra, motivo = f, "señal"
                    break
            if f.day >= p["dia_limite"]:
                fecha_compra = f
                break
        if fecha_compra is None:
            fecha_compra = grupo.index[-1]
        spot_eur = oro.loc[fecha_compra, "Close"] / eurusd_d.loc[fecha_compra]
        coste_oz = spot_eur * (1 + p["prima_compra_pct"] / 100)
        compras.append({"fecha": fecha_compra, "spot_eur": spot_eur, "onzas": importe / coste_oz,
                        "importe": importe, "motivo": motivo})
    return pd.DataFrame(compras)


def simular_hibrida(comp_c, comp_a):
    """D = DCA mensual (C) + compras extra del score (A). Mismas fechas y precios, sin volver a simular."""
    partes = [df for df in (comp_c, comp_a) if df is not None and not df.empty]
    if not partes:
        return pd.DataFrame()
    cols = ["fecha", "spot_eur", "onzas", "importe"]
    base = comp_c[cols].assign(origen="DCA") if comp_c is not None and not comp_c.empty else None
    extra = comp_a[cols].assign(origen="EXTRA") if comp_a is not None and not comp_a.empty else None
    return pd.concat([x for x in (base, extra) if x is not None]).sort_values("fecha").reset_index(drop=True)


def timing(compras, spot_eur):
    """Descuento de cada compra vs el precio medio de su mes natural (negativo = compró más barato)."""
    if compras is None or compras.empty:
        return None
    media_mes = spot_eur.groupby([spot_eur.index.year, spot_eur.index.month]).mean()
    difs = []
    for _, r in compras.iterrows():
        f = pd.Timestamp(r["fecha"])
        m = media_mes.get((f.year, f.month))
        if m:
            difs.append((r["spot_eur"] / m - 1) * 100)
    if not difs:
        return None
    difs = pd.Series(difs)
    return {"media_pct": float(difs.mean()), "mediana_pct": float(difs.median()),
            "pct_bajo_media": float((difs < 0).mean() * 100), "n": len(difs)}


# ──────────────────────────────────────────────────────────
# ESTADÍSTICAS
# ──────────────────────────────────────────────────────────
def estadisticas(compras, spot_eur_actual, p):
    if compras is None or compras.empty:
        return None
    invertido = compras["importe"].sum()
    onzas = compras["onzas"].sum()
    valor_liq = onzas * spot_eur_actual * (1 - p["spread_recompra_pct"] / 100)
    return {
        "compras": len(compras),
        "invertido_eur": invertido,
        "onzas": onzas,
        "gramos": onzas * ONZA_G,
        "coste_medio_eur_oz": invertido / onzas,          # media ponderada real (incluye prima)
        "valor_recompra_eur": valor_liq,
        "ganancia_eur": valor_liq - invertido,
        "rentabilidad_pct": (valor_liq - invertido) / invertido * 100,
    }


def serie_valor(compras, spot_eur, p):
    """Capital invertido y valor de recompra acumulados día a día."""
    if compras is None or compras.empty:
        return None, None
    c = compras.set_index("fecha")
    inv = c["importe"].groupby(level=0).sum().reindex(spot_eur.index, fill_value=0).cumsum()
    oz = c["onzas"].groupby(level=0).sum().reindex(spot_eur.index, fill_value=0).cumsum()
    return inv, oz * spot_eur * (1 - p["spread_recompra_pct"] / 100)


def resumen_log_real():
    if not os.path.exists(LOG_FILE):
        return None
    try:
        df = pd.read_csv(LOG_FILE)
    except Exception as e:
        return f"No se pudo leer {LOG_FILE}: {e}"
    if df.empty:
        return f"{LOG_FILE}: sin alertas registradas"
    comprado = df["comprado"].astype(str).str.lower().isin(["true", "1", "si", "sí"]).sum()
    return (f"{LOG_FILE}: {len(df)} alertas | score medio {df['puntuacion'].mean():.1f}/19 | "
            f"precio medio alerta {pd.to_numeric(df['precio_eur'], errors='coerce').mean():.0f} €/oz | "
            f"marcadas como compradas: {comprado}")


# ──────────────────────────────────────────────────────────
# GRÁFICO
# ──────────────────────────────────────────────────────────
def graficar(spot_eur, res, stats, p, anios):
    colors = {"bg": "#1a1a2e", "panel": "#16213e", "gold": "#ffd700", "green": "#00d4aa",
              "red": "#ff4757", "blue": "#7f7ff5", "grey": "#9a9ab0", "text": "#e0e0e0", "grid": "#2a2a4a"}
    fig, axes = plt.subplots(3, 1, figsize=(14, 13), gridspec_kw={"height_ratios": [3, 2.2, 2]})
    fig.patch.set_facecolor(colors["bg"])
    for ax in axes:
        ax.set_facecolor(colors["panel"])
        ax.tick_params(colors=colors["text"])
        for s in ax.spines.values():
            s.set_color(colors["grid"])

    # Panel 1: precio EUR + compras
    ax1 = axes[0]
    ax1.plot(spot_eur.index, spot_eur, color=colors["gold"], lw=1.4, label="Oro spot aprox. (€/oz)")
    if res["A"] is not None and not res["A"].empty:
        a = res["A"]
        ax1.scatter(a["fecha"], a["spot_eur"], s=40 + 60 * a["onzas"], marker="^", color=colors["green"],
                    zorder=5, label="A · SCORE (tamaño = onzas)")
    if res["B"] is not None and not res["B"].empty:
        b = res["B"]
        ax1.scatter(b["fecha"], b["spot_eur"] * 0.985, s=25, marker="^", color=colors["blue"],
                    zorder=4, label="B · CAÍDAS simples")
    for key, color, name in (("A", colors["green"], "A"), ("C", colors["grey"], "C")):
        st = stats.get(key)
        if st:
            ax1.axhline(st["coste_medio_eur_oz"], color=color, ls="--", lw=0.9, alpha=0.8,
                        label=f"Coste medio {name}: {st['coste_medio_eur_oz']:,.0f} €/oz")
    ax1.set_title(f"Oro en EUR — backtest {anios} años", color=colors["text"], fontsize=13)
    ax1.legend(facecolor=colors["panel"], labelcolor=colors["text"], fontsize=9, loc="upper left")

    # Panel 2: invertido vs valor, A vs C
    ax2 = axes[1]
    for key, color, name in (("A", colors["green"], "A · SCORE"), ("C", colors["grey"], "C · DCA mensual"),
                             ("E", colors["blue"], "E · Ventana")):
        inv, val = serie_valor(res.get(key), spot_eur, p)
        if inv is not None:
            ax2.plot(inv.index, inv, color=color, lw=1, ls=":", label=f"{name} invertido")
            ax2.plot(val.index, val, color=color, lw=1.6, label=f"{name} valor recompra")
    ax2.set_title("Capital invertido vs valor de recompra (A y C mismo capital; D = C + extras de A)", color=colors["text"], fontsize=12)
    ax2.set_ylabel("€", color=colors["text"])
    ax2.legend(facecolor=colors["panel"], labelcolor=colors["text"], fontsize=9, loc="upper left")

    for ax in axes[:2]:
        ax.grid(color=colors["grid"], alpha=0.5, lw=0.5)
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%b %Y"))
        ax.xaxis.set_major_locator(mdates.MonthLocator(interval=3))
        plt.setp(ax.xaxis.get_majorticklabels(), rotation=30)

    # Panel 3: tabla
    ax3 = axes[2]
    ax3.axis("off")
    filas, etiquetas = [], []
    for key, name in (("A", "A · SCORE"), ("B", "B · CAÍDAS"), ("C", "C · DCA mes"), ("D", "D · Híbrida"),
                      ("E", "E · Ventana")):
        st = stats.get(key)
        if not st:
            continue
        etiquetas.append(name)
        t = st.get("timing")
        filas.append([f"{st['compras']}", f"{st['invertido_eur']:,.0f} €", f"{st['onzas']:.2f}",
                      f"{st['coste_medio_eur_oz']:,.0f} €", f"{st['valor_recompra_eur']:,.0f} €",
                      f"{st['rentabilidad_pct']:+.1f}%", f"{t['media_pct']:+.2f}%" if t else "—"])
    if filas:
        t = ax3.table(cellText=filas, rowLabels=etiquetas,
                      colLabels=["Compras", "Invertido", "Onzas", "Coste medio/oz", "Valor recompra", "Rentab.", "vs media mes"],
                      cellLoc="center", loc="center", bbox=[0.1, 0.05, 0.9, 0.9])
        t.auto_set_font_size(False)
        t.set_fontsize(11)
        mejor = min((stats[k]["coste_medio_eur_oz"], k) for k in stats if stats[k])[1]
        for (r, c), cell in t.get_celld().items():
            cell.set_facecolor(colors["panel"])
            cell.set_edgecolor(colors["grid"])
            cell.set_text_props(color=colors["text"])
            if r == 0:
                cell.set_text_props(color=colors["gold"], fontweight="bold")
        ax3.set_title(f"Prima compra {p['prima_compra_pct']}% · recompra spot -{p['spread_recompra_pct']}% · "
                      f"menor coste medio: {mejor}", color=colors["text"], fontsize=11)

    plt.tight_layout(h_pad=2)
    nombre = f"dca_oro_backtest_{datetime.now().strftime('%Y%m%d')}.png"
    plt.savefig(nombre, dpi=150, bbox_inches="tight", facecolor=colors["bg"])
    print(f"Gráfico guardado: {nombre}")
    if matplotlib.get_backend().lower() not in ("agg", "pdf", "svg", "ps"):
        plt.show()


# ──────────────────────────────────────────────────────────
# MAIN
# ──────────────────────────────────────────────────────────
def ejecutar(oro, eurusd, dxy, anios, p=PARAMS, mostrar=True):
    eurusd_d = eurusd.reindex(oro.index).ffill().bfill()
    dxy_d = dxy.reindex(oro.index).ffill()
    spot_eur_all = oro["Close"] / eurusd_d

    inicio = oro.index[-1] - pd.DateOffset(years=anios)
    cfg = dict(MONITOR_CONFIG, soportes=[], resistencias=[])  # sin niveles manuales (sesgo a posteriori)
    monitor = GoldDCAMonitorV2.solo_calculo(cfg)

    comp_a, scores = simular_score(oro, eurusd_d, dxy_d, inicio, monitor, p)
    comp_b = simular_caidas(oro, eurusd_d, inicio, p)
    capital = comp_a["importe"].sum() if not comp_a.empty else 10000.0
    comp_c = simular_dca_mensual(oro, eurusd_d, inicio, capital, p)
    comp_d = simular_hibrida(comp_c, comp_a)
    comp_e = simular_dca_ventana(oro, eurusd_d, inicio, capital, scores, cfg, p)

    spot_actual = float(spot_eur_all.iloc[-1])
    res = {"A": comp_a, "B": comp_b, "C": comp_c, "D": comp_d, "E": comp_e}
    stats = {k: estadisticas(v, spot_actual, p) for k, v in res.items()}
    spot_periodo = spot_eur_all[spot_eur_all.index >= inicio]
    tim = {k: timing(v, spot_periodo) for k, v in res.items() if k != "D"}
    for k in stats:
        if stats[k] and tim.get(k):
            stats[k]["timing"] = tim[k]

    if mostrar:
        print("=" * 72)
        print(f"BACKTEST {anios} años | {inicio.date()} → {oro.index[-1].date()} | spot actual {spot_actual:,.0f} €/oz")
        print("=" * 72)
        for key, name in (("A", "A · SCORE (monitor)"), ("B", "B · CAÍDAS simples"), ("C", "C · DCA mensual"),
                          ("D", "D · DCA + extra score"), ("E", "E · DCA con ventana")):
            st = stats[key]
            if not st:
                print(f"{name:24} sin compras")
                continue
            print(f"{name:24} {st['compras']:>3} compras | {st['invertido_eur']:>9,.0f} € | {st['onzas']:>6.2f} oz | "
                  f"coste medio {st['coste_medio_eur_oz']:>7,.0f} €/oz | {st['rentabilidad_pct']:>+6.1f}%")
        if stats["A"] and stats["C"]:
            dif = (stats["A"]["coste_medio_eur_oz"] / stats["C"]["coste_medio_eur_oz"] - 1) * 100
            print(f"\nSCORE vs DCA mensual: coste medio {dif:+.2f}% "
                  f"({'mejor' if dif < 0 else 'peor'} que comprar a ciegas cada mes)")
        if stats["E"] and stats["C"]:
            dif = (stats["E"]["coste_medio_eur_oz"] / stats["C"]["coste_medio_eur_oz"] - 1) * 100
            n_senal = int((comp_e["motivo"] == "señal").sum()) if not comp_e.empty else 0
            print(f"VENTANA vs DCA mensual: coste medio {dif:+.2f}% "
                  f"({n_senal}/{len(comp_e)} meses compró en señal, el resto el día {p['dia_limite']})")
        if stats["D"] and stats["C"]:
            dif = (stats["D"]["coste_medio_eur_oz"] / stats["C"]["coste_medio_eur_oz"] - 1) * 100
            print(f"HÍBRIDA vs DCA mensual: coste medio {dif:+.2f}% "
                  f"→ las compras extra del score {'ABARATAN' if dif < 0 else 'ENCARECEN'} la media")

        print("\nTIMING (precio de compra vs media de su mismo mes; negativo = compra más barata):")
        for key, name in (("A", "A · SCORE"), ("B", "B · CAÍDAS"), ("C", "C · DCA día 1"), ("E", "E · VENTANA")):
            t = tim.get(key)
            if t:
                print(f"  {name:14} media {t['media_pct']:+.2f}% | mediana {t['mediana_pct']:+.2f}% | "
                      f"{t['pct_bajo_media']:.0f}% de compras bajo la media ({t['n']} compras)")
        ta, tc = tim.get("A"), tim.get("C")
        if ta and tc:
            ventaja = ta["media_pct"] - tc["media_pct"]
            print(f"  → El score elige el día {abs(ventaja):.2f} pts {'MEJOR' if ventaja < 0 else 'PEOR'} que comprar el día 1. "
                  f"Si es mejor pero A sigue perdiendo en coste medio, el problema es esperar, no el día elegido.")
        if not scores.empty:
            print(f"Distribución de score en el periodo: media {scores['score'].mean():.1f}, "
                  f"p90 {scores['score'].quantile(0.9):.0f}, días con score≥7: {(scores['score'] >= 7).sum()}, "
                  f"días con caída≥umbral: {(scores['caida'] <= -cfg['umbral_minimo']).sum()}")
        if stats["A"] and stats["A"]["compras"] < 10:
            print("⚠️  Menos de 10 compras: el resultado es anecdótico, no estadístico.")
        log = resumen_log_real()
        if log:
            print(f"\nRegistro real → {log}")
        graficar(spot_eur_all[spot_eur_all.index >= inicio], res, stats, p, anios)
    return res, stats, scores


def main():
    ap = argparse.ArgumentParser(description="Backtest DCA oro: score del monitor vs caídas vs DCA mensual")
    ap.add_argument("--anios", type=int, default=2)
    ap.add_argument("--prima", type=float, default=PARAMS["prima_compra_pct"])
    ap.add_argument("--cooldown", type=int, default=PARAMS["cooldown_dias"])
    ap.add_argument("--dia-limite", type=int, default=PARAMS["dia_limite"])
    args = ap.parse_args()
    p = dict(PARAMS, prima_compra_pct=args.prima, cooldown_dias=args.cooldown, dia_limite=args.dia_limite)

    print("Descargando GC=F, EURUSD y DXY...")
    oro, eurusd, dxy = cargar_datos(args.anios)
    ejecutar(oro, eurusd, dxy, args.anios, p)


if __name__ == "__main__":
    main()