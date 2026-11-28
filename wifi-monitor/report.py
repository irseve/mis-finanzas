#!/usr/bin/env python3
"""Resumen del diagnóstico: compara cable, WiFi 2.4 y WiFi 5 y sugiere qué hacer.

Uso:  python report.py --vm-url http://IP_DEL_NAS:8428 --days 7
"""
import argparse
import json
import urllib.parse
import urllib.request


def q(url, expr):
    qs = urllib.parse.urlencode({"query": expr})
    with urllib.request.urlopen(f"{url.rstrip('/')}/api/v1/query?{qs}", timeout=30) as r:
        data = json.load(r)
    return {x["metric"].get("route", "?"): float(x["value"][1]) for x in data["data"]["result"]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--vm-url", default="http://127.0.0.1:8428")
    ap.add_argument("--days", type=int, default=7)
    a = ap.parse_args()
    w = f"{a.days}d"
    m = {
        "loss_gw": f'avg by(route)(avg_over_time(net_ping_loss_percent{{target="gateway"}}[{w}]))',
        "p95_gw": f'max by(route)(quantile_over_time(0.95, net_ping_avg_ms{{target="gateway"}}[{w}]))',
        "jit_gw": f'avg by(route)(avg_over_time(net_ping_jitter_ms{{target="gateway"}}[{w}]))',
        "loss_net": f'avg by(route)(avg_over_time(net_ping_loss_percent{{target="cloudflare"}}[{w}]))',
        "dns_p95": f'max by(route)(quantile_over_time(0.95, net_dns_ms{{resolver="router"}}[{w}]))',
        "flaps": f"max by(route)(max_over_time(net_link_carrier_changes_total[{w}]) - min_over_time(net_link_carrier_changes_total[{w}]))",
        "disc": f"sum by(route)(increase(net_wifi_disconnects_total[{w}]))",
        "dbm": f"avg by(route)(avg_over_time(net_wifi_signal_dbm[{w}]))",
        "speed": f"min by(route)(min_over_time(net_link_speed_mbps[{w}]))",
        "dl": f'avg by(route)(avg_over_time(net_speed_mbps{{direction="down"}}[{w}]))',
        "ul": f'avg by(route)(avg_over_time(net_speed_mbps{{direction="up"}}[{w}]))',
        "idle": f'avg by(route)(avg_over_time(net_ping_avg_ms{{target="cloudflare"}}[{w}]))',
        "loaded": f'avg by(route)(avg_over_time(net_loaded_ping_avg_ms{{direction="down"}}[{w}]))',
    }
    r = {k: q(a.vm_url, v) for k, v in m.items()}
    routes = [x for x in ("cable", "wifi24", "wifi5") if any(x in d for d in r.values())]
    if not routes:
        raise SystemExit("Sin datos todavía. ¿Están corriendo las sondas?")

    cols = [("loss_gw", "Pérd.router %", "{:.2f}"), ("p95_gw", "Lat p95 ms", "{:.1f}"),
            ("jit_gw", "Jitter ms", "{:.1f}"), ("loss_net", "Pérd.inet %", "{:.2f}"),
            ("dns_p95", "DNS p95 ms", "{:.1f}"), ("flaps", "Caídas enlace", "{:.0f}"),
            ("disc", "Desconex.WiFi", "{:.0f}"), ("dbm", "Señal dBm", "{:.0f}"),
            ("speed", "Vel.puerto", "{:.0f}")]
    print(f"\nDiagnóstico de los últimos {a.days} días\n")
    print(f"{'ruta':8}" + "".join(f"{c[1]:>15}" for c in cols))
    for rt in routes:
        print(f"{rt:8}" + "".join(
            f"{(c[2].format(r[c[0]][rt]) if rt in r[c[0]] else '-'):>15}" for c in cols))

    if r["dl"]:
        print(f"\n{'ruta':8}{'Bajada Mbps':>15}{'Subida Mbps':>15}{'Lat.reposo ms':>15}{'Lat.carga ms':>15}")
        for rt in routes:
            f = lambda k: f"{r[k][rt]:.1f}" if rt in r[k] else "-"
            print(f"{rt:8}{f('dl'):>15}{f('ul'):>15}{f('idle'):>15}{f('loaded'):>15}")

    g = lambda k, rt, d=0.0: r[k].get(rt, d)
    print("\nConclusiones:")
    for rt in routes:
        if rt in r["loaded"] and rt in r["idle"] and r["loaded"][rt] - r["idle"][rt] > 100:
            print(f"- {rt}: la latencia sube más de 100 ms bajo carga (bufferbloat): el lag aparece "
                  "cuando hay descargas o subidas. Ayuda activar SQM/QoS en un router que lo soporte.")
    cable_bad = "cable" in routes and (g("loss_gw", "cable") > 0.5 or g("flaps", "cable") > 0)
    bands_bad = [rt for rt in routes if rt != "cable" and (
        g("loss_gw", rt) > 1 or g("p95_gw", rt) > 30 or g("disc", rt) > 0)]
    inet_bad = [rt for rt in routes if g("loss_net", rt) > 1 and g("loss_gw", rt) <= 0.5]
    if "cable" in routes and 0 < g("speed", "cable", 1000) < 1000:
        print("- El puerto negoció menos de 1000 Mbps. El HG6145F tiene 4 puertos gigabit, así que sospecha del cable o del puerto: prueba otro cable y otro puerto LAN.")
    if cable_bad:
        print("- El CABLE/PUERTO también tiene fallas: el problema incluye el router o sus puertos.")
        print("  Pide a Total Play que cambie el equipo; un router nuevo detrás de este no lo arregla.")
    elif bands_bad:
        names = {"wifi24": "2.4 GHz", "wifi5": "5 GHz"}
        print("- Cable estable pero falla el WiFi en: " + ", ".join(names.get(b, b) for b in bands_bad) + ".")
        print("  Primero prueba cambiar de canal. Si sigue igual, comprar un AP/router, conectarlo por cable")
        print("  y apagar el WiFi del router de Total Play tiene sentido.")
    elif len(inet_bad) == len(routes):
        print("- Router y cable bien, pero hay pérdida hacia internet en todas las rutas: es el ISP/ONT.")
        print("  Reclama a Total Play con estas cifras; comprar un router no ayudaría.")
    else:
        print("- No hay evidencia de fallas en este periodo. Si el problema es ocasional, extiende la medición.")


if __name__ == "__main__":
    main()
