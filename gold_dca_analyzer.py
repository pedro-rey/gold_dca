"""
Analizador DCA Oro — Visualización de resultados históricos
============================================================
Analiza el CSV de registro y muestra estadísticas de tu DCA.

Uso:
    python gold_dca_analyzer.py
"""

import pandas as pd
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
import yfinance as yf
import numpy as np
import os
from datetime import datetime, timedelta

CSV_DIR = "csv"
LOG_FILE = os.path.join(CSV_DIR, "registro_dca_oro_v2.csv")

def cargar_precio_historico():
    """Carga el histórico del oro de los últimos 2 años."""
    ticker = yf.Ticker("GC=F")
    df = ticker.history(period="2y", interval="1d")
    df.index = pd.to_datetime(df.index).tz_localize(None)
    return df

def simular_dca_caidas(df_precio, umbral_base=3.0, umbral_medio=5.0, umbral_fuerte=8.0,
                        importe_base=300, importe_medio=500, importe_fuerte=1000, ventana=5):
    """
    Simula el DCA por caídas sobre el histórico real del oro.
    Devuelve DataFrame con todas las compras simuladas.
    """
    compras = []
    ultima_compra = {}

    for i in range(ventana, len(df_precio)):
        precio_hoy = df_precio["Close"].iloc[i]
        precio_ref  = df_precio["Close"].iloc[i - ventana]
        caida_pct   = (precio_hoy - precio_ref) / precio_ref * 100
        fecha        = df_precio.index[i]
        semana        = fecha.strftime("%Y-W%U")

        if caida_pct <= -umbral_fuerte and ultima_compra.get(f"fuerte_{semana}") is None:
            compras.append({"fecha": fecha, "precio": precio_hoy, "importe": importe_fuerte, "tipo": "FUERTE", "caida": caida_pct})
            ultima_compra[f"fuerte_{semana}"] = True
        elif caida_pct <= -umbral_medio and ultima_compra.get(f"medio_{semana}") is None:
            compras.append({"fecha": fecha, "precio": precio_hoy, "importe": importe_medio, "tipo": "MEDIO", "caida": caida_pct})
            ultima_compra[f"medio_{semana}"] = True
        elif caida_pct <= -umbral_base and ultima_compra.get(f"base_{semana}") is None:
            compras.append({"fecha": fecha, "precio": precio_hoy, "importe": importe_base, "tipo": "BASE", "caida": caida_pct})
            ultima_compra[f"base_{semana}"] = True

    return pd.DataFrame(compras)

def calcular_estadisticas(df_compras, precio_actual):
    """Calcula estadísticas del DCA."""
    if df_compras.empty:
        return {}

    total_invertido  = df_compras["importe"].sum()
    onza_usd         = 31.1035
    gramos_total     = sum(row["importe"] / 0.92 / (row["precio"] / onza_usd) * onza_usd
                           for _, row in df_compras.iterrows())
    valor_actual_usd = gramos_total / onza_usd * precio_actual
    valor_actual_eur = valor_actual_usd * 0.92
    ganancia_eur     = valor_actual_eur - total_invertido
    rentabilidad     = ganancia_eur / total_invertido * 100
    precio_medio_usd = df_compras["precio"].mean()
    mejor_compra     = df_compras["precio"].min()
    peor_compra      = df_compras["precio"].max()

    return {
        "total_invertido":  total_invertido,
        "num_compras":      len(df_compras),
        "gramos_acumulados": round(gramos_total, 2),
        "onzas_acumuladas":  round(gramos_total / onza_usd, 3),
        "valor_actual_eur":  round(valor_actual_eur, 2),
        "ganancia_eur":      round(ganancia_eur, 2),
        "rentabilidad":      round(rentabilidad, 2),
        "precio_medio_usd":  round(precio_medio_usd, 2),
        "mejor_compra_usd":  round(mejor_compra, 2),
        "peor_compra_usd":   round(peor_compra, 2),
    }

def graficar(df_precio, df_compras, stats):
    """Genera gráfico completo del DCA."""
    fig, axes = plt.subplots(3, 1, figsize=(14, 12))
    fig.patch.set_facecolor("#1a1a2e")
    colors = {"bg": "#1a1a2e", "panel": "#16213e", "gold": "#ffd700",
              "green": "#00d4aa", "red": "#ff4757", "blue": "#5352ed",
              "text": "#e0e0e0", "grid": "#2a2a4a"}

    for ax in axes:
        ax.set_facecolor(colors["panel"])
        ax.tick_params(colors=colors["text"])
        ax.xaxis.label.set_color(colors["text"])
        ax.yaxis.label.set_color(colors["text"])
        for spine in ax.spines.values():
            spine.set_color(colors["grid"])

    fechas = df_precio.index

    # ── PANEL 1: Precio + puntos de compra ──────────────
    ax1 = axes[0]
    ax1.plot(fechas, df_precio["Close"], color=colors["gold"], linewidth=1.5, label="Oro XAU/USD")

    if not df_compras.empty:
        for tipo, color, marker, size in [
            ("FUERTE", colors["green"], "^", 150),
            ("MEDIO",  colors["blue"],  "^", 100),
            ("BASE",   "#aaaaff",       "^", 70),
        ]:
            mask = df_compras["tipo"] == tipo
            if mask.any():
                ax1.scatter(df_compras[mask]["fecha"], df_compras[mask]["precio"],
                           color=color, marker=marker, s=size, zorder=5,
                           label=f"Compra {tipo}", alpha=0.9)

    ax1.set_title("Oro XAU/USD — Puntos de compra DCA por caídas", color=colors["text"], fontsize=13, pad=10)
    ax1.set_ylabel("USD/oz", color=colors["text"])
    ax1.legend(facecolor=colors["panel"], labelcolor=colors["text"], fontsize=9)
    ax1.grid(color=colors["grid"], alpha=0.5, linewidth=0.5)
    ax1.xaxis.set_major_formatter(mdates.DateFormatter("%b %Y"))
    ax1.xaxis.set_major_locator(mdates.MonthLocator(interval=3))
    plt.setp(ax1.xaxis.get_majorticklabels(), rotation=30)

    # ── PANEL 2: Capital invertido vs valor actual ───────
    ax2 = axes[1]
    if not df_compras.empty:
        invertido_acum = []
        valor_acum     = []
        onza           = 31.1035
        gramos_acum    = 0

        for fecha in fechas:
            compras_hasta = df_compras[df_compras["fecha"] <= fecha]
            inv = compras_hasta["importe"].sum()
            g   = sum(r["importe"] / 0.92 / (r["precio"] / onza) * onza
                      for _, r in compras_hasta.iterrows())
            gramos_acum = g
            precio_fecha = df_precio.loc[df_precio.index <= fecha, "Close"].iloc[-1] if not df_precio.loc[df_precio.index <= fecha].empty else 0
            val_eur = g / onza * precio_fecha * 0.92
            invertido_acum.append(inv)
            valor_acum.append(val_eur)

        ax2.fill_between(fechas, invertido_acum, alpha=0.3, color=colors["blue"])
        ax2.fill_between(fechas, valor_acum,     alpha=0.3, color=colors["green"])
        ax2.plot(fechas, invertido_acum, color=colors["blue"],  linewidth=1.5, label="Invertido (€)")
        ax2.plot(fechas, valor_acum,     color=colors["green"], linewidth=1.5, label="Valor actual (€)")

    ax2.set_title("Capital invertido vs valor de mercado", color=colors["text"], fontsize=13, pad=10)
    ax2.set_ylabel("Euros (€)", color=colors["text"])
    ax2.legend(facecolor=colors["panel"], labelcolor=colors["text"], fontsize=9)
    ax2.grid(color=colors["grid"], alpha=0.5, linewidth=0.5)
    ax2.xaxis.set_major_formatter(mdates.DateFormatter("%b %Y"))
    ax2.xaxis.set_major_locator(mdates.MonthLocator(interval=3))
    plt.setp(ax2.xaxis.get_majorticklabels(), rotation=30)

    # ── PANEL 3: Tabla de estadísticas ──────────────────
    ax3 = axes[2]
    ax3.axis("off")

    if stats:
        gan_color = colors["green"] if stats["ganancia_eur"] >= 0 else colors["red"]
        tabla_datos = [
            ["💰 Total invertido",    f"{stats['total_invertido']:,.0f} €"],
            ["📊 Nº de compras",       f"{stats['num_compras']}"],
            ["⚖️  Gramos acumulados",  f"{stats['gramos_acumulados']} g ({stats['onzas_acumuladas']} oz)"],
            ["💎 Valor actual",        f"{stats['valor_actual_eur']:,.2f} €"],
            ["📈 Ganancia neta",       f"{stats['ganancia_eur']:+,.2f} €"],
            ["🎯 Rentabilidad",        f"{stats['rentabilidad']:+.1f}%"],
            ["📉 Precio medio compra", f"${stats['precio_medio_usd']:,.2f} USD/oz"],
            ["✅ Mejor compra",        f"${stats['mejor_compra_usd']:,.2f} USD/oz"],
            ["❌ Peor compra",         f"${stats['peor_compra_usd']:,.2f} USD/oz"],
        ]

        tabla = ax3.table(
            cellText=tabla_datos,
            colLabels=["Métrica", "Valor"],
            cellLoc="left",
            loc="center",
            bbox=[0.1, 0.0, 0.8, 1.0]
        )
        tabla.auto_set_font_size(False)
        tabla.set_fontsize(11)

        for (row, col), cell in tabla.get_celld().items():
            cell.set_facecolor(colors["panel"])
            cell.set_edgecolor(colors["grid"])
            if row == 0:
                cell.set_facecolor(colors["bg"])
                cell.set_text_props(color=colors["gold"], fontweight="bold")
            elif col == 1 and row == 5:  # Rentabilidad
                cell.set_text_props(color=colors["green"] if stats["rentabilidad"] >= 0 else colors["red"])
            elif col == 1 and row == 4:  # Ganancia
                cell.set_text_props(color=gan_color)
            else:
                cell.set_text_props(color=colors["text"])

    ax3.set_title("Estadísticas del DCA", color=colors["text"], fontsize=13, pad=10)

    plt.tight_layout(h_pad=2)
    nombre = f"dca_oro_analisis_{datetime.now().strftime('%Y%m%d')}.png"
    plt.savefig(nombre, dpi=150, bbox_inches="tight", facecolor=colors["bg"])
    print(f"📊 Gráfico guardado: {nombre}")
    plt.show()


def main():
    print("📊 Analizador DCA Oro")
    print("=" * 50)

    # Cargar precio histórico
    print("⬇️  Cargando histórico del oro (2 años)...")
    df_precio = cargar_precio_historico()
    precio_actual = float(df_precio["Close"].iloc[-1])
    print(f"✅ Precio actual: ${precio_actual:.2f} USD/oz")

    # Simular DCA por caídas
    print("\n🔄 Simulando estrategia DCA por caídas...")
    df_compras = simular_dca_caidas(
        df_precio,
        umbral_base=3.0,   umbral_medio=5.0,   umbral_fuerte=8.0,
        importe_base=300,  importe_medio=500,  importe_fuerte=1000,
        ventana=5
    )

    if df_compras.empty:
        print("⚠️  No se encontraron caídas en el período analizado")
        return

    print(f"✅ Encontradas {len(df_compras)} oportunidades de compra")

    # Calcular estadísticas
    stats = calcular_estadisticas(df_compras, precio_actual)

    print("\n" + "=" * 50)
    print("📈 RESULTADOS DE LA SIMULACIÓN")
    print("=" * 50)
    for k, v in stats.items():
        print(f"  {k}: {v}")

    # Graficar
    print("\n📊 Generando gráfico...")
    graficar(df_precio, df_compras, stats)


if __name__ == "__main__":
    main()
