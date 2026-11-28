#!/usr/bin/env python3
"""Sonda de red: mide ping, DNS y, según el rol, el puerto cable o el WiFi.

Roles:
  cable  -> NAS/Linux (o cualquier OS sin métricas de puerto): ping, DNS, estado del puerto.
  wifi   -> laptop Windows: alterna entre las redes de cada banda y mide cada una.

Solo usa la librería estándar de Python 3.8+. Envía las métricas a VictoriaMetrics.
"""
import argparse
import concurrent.futures as cf
import platform
import random
import re
import socket
import statistics
import struct
import subprocess
import sys
import threading
import time
import urllib.request

IS_WIN = platform.system() == "Windows"
HOST = socket.gethostname()
EXTERNAL = {"cloudflare": "1.1.1.1", "google": "8.8.8.8"}
TIME_RE = re.compile(r"(?:time|tiempo|zeit|temps)\s*[=<]\s*([\d.,]+)\s*m", re.I)


# ---------------------------------------------------------------- ping / DNS
def parse_ping(output, sent):
    """Cuenta respuestas (líneas con TTL y tiempo); funciona en cualquier idioma."""
    times = []
    for line in output.splitlines():
        m = TIME_RE.search(line)
        if m and "ttl" in line.lower():
            times.append(float(m.group(1).replace(",", ".")))
    loss = max(0.0, 100.0 * (sent - len(times)) / sent)
    return {"loss": loss, "times": times}


def ping(target, count=5, iface=None):
    if IS_WIN:
        cmd = ["ping", "-n", str(count), "-w", "1000", target]
    else:
        cmd = ["ping", "-c", str(count), "-W", "1"] + (["-I", iface] if iface else []) + [target]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, errors="replace",
                             timeout=count * 2 + 5).stdout
    except Exception:
        out = ""
    return parse_ping(out, count)


def ping_metrics(target_name, res, route):
    labels = {"route": route, "target": target_name}
    t = res["times"]
    out = [("net_ping_loss_percent", labels, res["loss"])]
    if t:
        jitter = statistics.mean(abs(a - b) for a, b in zip(t, t[1:])) if len(t) > 1 else 0.0
        out += [("net_ping_avg_ms", labels, statistics.mean(t)),
                ("net_ping_max_ms", labels, max(t)),
                ("net_ping_jitter_ms", labels, jitter)]
    return out


def dns_query(server, name="example.com", timeout=2.0):
    """Devuelve los ms que tarda un servidor DNS en responder, o None si falla."""
    qid = random.randrange(65536)
    qname = b"".join(bytes([len(p)]) + p.encode() for p in name.split(".")) + b"\0"
    packet = struct.pack(">HHHHHH", qid, 0x0100, 1, 0, 0, 0) + qname + struct.pack(">HH", 1, 1)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    t0 = time.perf_counter()
    try:
        sock.sendto(packet, (server, 53))
        data, _ = sock.recvfrom(512)
    except OSError:
        return None
    finally:
        sock.close()
    ms = (time.perf_counter() - t0) * 1000
    if len(data) < 12:
        return None
    rid, flags, _, ancount = struct.unpack(">HHHH", data[:8])
    return ms if rid == qid and (flags & 0xF) == 0 and ancount > 0 else None


def default_gateway(iface=None):
    try:
        if IS_WIN:
            out = subprocess.run(["route", "print", "-4", "0.0.0.0"], capture_output=True,
                                 text=True, errors="replace").stdout
            best = None
            for m in re.finditer(r"^\s*0\.0\.0\.0\s+0\.0\.0\.0\s+(\d+\.\d+\.\d+\.\d+)\s+\S+\s+(\d+)",
                                 out, re.M):
                if best is None or int(m.group(2)) < best[0]:
                    best = (int(m.group(2)), m.group(1))
            return best[1] if best else None
        with open("/proc/net/route") as f:
            for line in list(f)[1:]:
                p = line.split()
                if p[1] == "00000000" and int(p[3], 16) & 2 and (not iface or p[0] == iface):
                    return socket.inet_ntoa(struct.pack("<L", int(p[2], 16)))
    except Exception:
        pass
    return None


def measure(route, gateway, iface, count=5):
    targets = dict(EXTERNAL)
    if gateway:
        targets["gateway"] = gateway
    resolvers = {"cloudflare": "1.1.1.1"}
    if gateway:
        resolvers["router"] = gateway
    out = []
    with cf.ThreadPoolExecutor(8) as ex:
        pings = {k: ex.submit(ping, v, count, iface) for k, v in targets.items()}
        dns = {k: ex.submit(dns_query, v) for k, v in resolvers.items()}
        for k, fut in pings.items():
            out += ping_metrics(k, fut.result(), route)
        for k, fut in dns.items():
            ms = fut.result()
            labels = {"route": route, "resolver": k}
            out.append(("net_dns_ok", labels, 0 if ms is None else 1))
            if ms is not None:
                out.append(("net_dns_ms", labels, ms))
    return out


def outage_metrics(route, has_gateway):
    names = list(EXTERNAL) + (["gateway"] if has_gateway else [])
    return [("net_ping_loss_percent", {"route": route, "target": n}, 100.0) for n in names]


# ------------------------------------------------- velocidad y latencia bajo carga
UA = {"User-Agent": "Mozilla/5.0 (compatible; wifi-monitor)"}


def _download(url, timeout=60):
    got = 0
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        while True:
            chunk = r.read(65536)
            if not chunk:
                return got
            got += len(chunk)


def _upload(url, payload, timeout=60):
    req = urllib.request.Request(url, data=payload, method="POST",
                                 headers={**UA, "Content-Type": "application/octet-stream"})
    urllib.request.urlopen(req, timeout=timeout).read()
    return len(payload)


def _loaded(transfer_once, ping_target, iface, ping_count=5):
    """Transfiere datos sin parar mientras mide ping: da Mbps y latencia bajo carga."""
    stop = threading.Event()
    st = {"bytes": 0, "err": None}
    t0 = time.perf_counter()

    def work():
        while not stop.is_set():
            try:
                st["bytes"] += transfer_once()
            except Exception as e:  # noqa: BLE001
                st["err"] = e
                return

    th = threading.Thread(target=work, daemon=True)
    th.start()
    time.sleep(1.0)  # deja que la transferencia tome velocidad
    res = ping(ping_target, ping_count, iface)
    stop.set()
    th.join(timeout=90)
    elapsed = time.perf_counter() - t0
    if st["err"]:
        print(f"[aviso] prueba de velocidad: {st['err']}", file=sys.stderr, flush=True)
    mbps = st["bytes"] * 8 / 1e6 / elapsed if st["bytes"] else None
    return mbps, res


def speedtest_metrics(route, args, iface):
    base = args.speedtest_url.rstrip("/")
    down_n = int(args.speedtest_down_mb * 1e6)
    payload = bytes(int(args.speedtest_up_mb * 1e6))
    tests = [("down", lambda: _download(f"{base}/__down?bytes={down_n}")),
             ("up", lambda: _upload(f"{base}/__up", payload))]
    out = []
    for direction, fn in tests:
        mbps, res = _loaded(fn, args.speedtest_ping_target, iface)
        labels = {"route": route, "direction": direction}
        out.append(("net_speed_ok", labels, 0 if mbps is None else 1))
        if mbps is not None:
            out.append(("net_speed_mbps", labels, mbps))
        out.append(("net_loaded_ping_loss_percent", labels, res["loss"]))
        if res["times"]:
            out.append(("net_loaded_ping_avg_ms", labels, statistics.mean(res["times"])))
            out.append(("net_loaded_ping_max_ms", labels, max(res["times"])))
    return out


# ------------------------------------------------------------- puerto cable
def link_metrics(iface):
    base = f"/sys/class/net/{iface}/"
    items = {
        "net_link_carrier": "carrier",
        "net_link_speed_mbps": "speed",
        "net_link_carrier_changes_total": "carrier_changes",
        "net_link_rx_errors_total": "statistics/rx_errors",
        "net_link_tx_errors_total": "statistics/tx_errors",
        "net_link_rx_dropped_total": "statistics/rx_dropped",
        "net_link_tx_dropped_total": "statistics/tx_dropped",
    }
    labels = {"route": "cable", "iface": iface}
    out = []
    for name, path in items.items():
        try:
            with open(base + path) as f:
                out.append((name, labels, float(f.read().strip())))
        except (OSError, ValueError):
            pass
    return out


# --------------------------------------------------------------------- WiFi
def wifi_info():
    """Estado de la conexión WiFi en Windows (netsh), o None si no hay conexión."""
    out = subprocess.run(["netsh", "wlan", "show", "interfaces"], capture_output=True,
                         text=True, errors="replace").stdout
    ssid = re.search(r"^\s*SSID\s*:\s*(.+?)\s*$", out, re.M)
    if not ssid:
        return None
    sig = re.search(r":\s*(\d+)%", out)
    chan = re.search(r"^\s*(?:Channel|Canal)\s*:\s*(\d+)", out, re.M | re.I)
    rx = re.search(r"^\s*(?:Receive rate|Velocidad de recepci\S*)[^:]*:\s*([\d.,]+)", out, re.M | re.I)
    tx = re.search(r"^\s*(?:Transmit rate|Velocidad de transmisi\S*)[^:]*:\s*([\d.,]+)", out, re.M | re.I)

    def num(m):
        return float(m.group(1).replace(",", ".")) if m else None

    pct = num(sig)
    return {"ssid": ssid.group(1), "signal_pct": pct,
            "signal_dbm": pct / 2 - 100 if pct is not None else None,
            "channel": num(chan), "rx": num(rx), "tx": num(tx)}


def wifi_connect(ssid):
    subprocess.run(["netsh", "wlan", "connect", f"name={ssid}", f"ssid={ssid}"],
                   capture_output=True)


def wifi_metrics(route, info):
    labels = {"route": route, "ssid": info["ssid"]}
    pairs = [("net_wifi_signal_pct", info["signal_pct"]), ("net_wifi_signal_dbm", info["signal_dbm"]),
             ("net_wifi_channel", info["channel"]), ("net_wifi_rx_rate_mbps", info["rx"]),
             ("net_wifi_tx_rate_mbps", info["tx"])]
    return [("net_wifi_connected", {"route": route}, 1)] + \
           [(n, labels, v) for n, v in pairs if v is not None]


# --------------------------------------------------------------------- envío
def fmt(name, labels, value, ts_ms):
    lab = ",".join(f'{k}="{v}"' for k, v in sorted({**labels, "host": HOST}.items()))
    return f"{name}{{{lab}}} {value} {ts_ms}"


def push(url, lines):
    req = urllib.request.Request(url.rstrip("/") + "/api/v1/import/prometheus",
                                 data=("\n".join(lines) + "\n").encode(), method="POST")
    urllib.request.urlopen(req, timeout=10).read()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--role", choices=["cable", "wifi"], required=True)
    ap.add_argument("--vm-url", default="http://127.0.0.1:8428", help="URL de VictoriaMetrics")
    ap.add_argument("--iface", help="interfaz de red (cable: eth0)")
    ap.add_argument("--gateway", help="IP del router (si no, se detecta sola)")
    ap.add_argument("--interval", type=int, default=15, help="segundos entre mediciones")
    ap.add_argument("--wifi-routes", default="wifi24=Totalplay-2.4G-3d18,wifi5=Totalplay-5G-3d18",
                    help="ruta=SSID separadas por coma (rol wifi)")
    ap.add_argument("--switch-minutes", type=float, default=5, help="minutos por banda")
    ap.add_argument("--ping-count", type=int, default=5, help="pings por medición (más = más fino)")
    ap.add_argument("--speedtest-minutes", type=float, default=0,
                    help="cada cuántos minutos medir velocidad y latencia bajo carga (0 = no)")
    ap.add_argument("--speedtest-down-mb", type=float, default=25, help="MB por descarga")
    ap.add_argument("--speedtest-up-mb", type=float, default=10, help="MB por subida")
    ap.add_argument("--speedtest-url", default="https://speed.cloudflare.com")
    ap.add_argument("--speedtest-ping-target", default="1.1.1.1")
    ap.add_argument("--dry-run", action="store_true", help="imprime en vez de enviar")
    ap.add_argument("--once", action="store_true", help="una sola medición y termina")
    args = ap.parse_args()

    if args.role == "wifi" and not IS_WIN:
        sys.exit("El rol wifi solo está implementado para Windows (netsh).")
    routes = [tuple(x.split("=", 1)) for x in args.wifi_routes.split(",")] if args.role == "wifi" else []

    pending, disconnects, last_speed = [], {r: 0 for r, _ in routes}, {}
    cur, window_start, grace_until, was_connected = 0, 0.0, 0.0, False
    while True:
        cycle_start = time.time()
        gateway = args.gateway or default_gateway(args.iface)
        metrics, route = [], "cable"

        if args.role == "wifi":
            now = time.time()
            if window_start and now - window_start >= args.switch_minutes * 60:
                cur = (cur + 1) % len(routes)
                window_start = 0
            if not window_start:
                window_start, grace_until, was_connected = now, now + 25, False
                wifi_connect(routes[cur][1])
            route, wanted = routes[cur]
            info = wifi_info()
            ok = bool(info and info["ssid"] == wanted)
            if time.time() < grace_until and not ok:
                time.sleep(3)  # cambiando de banda: no cuenta como falla
                continue
            if ok:
                grace_until, was_connected = 0, True
                metrics += wifi_metrics(route, info)
            else:
                if was_connected:
                    disconnects[route] += 1
                    was_connected = False
                metrics += [("net_wifi_connected", {"route": route}, 0)]
                metrics += outage_metrics(route, bool(gateway))
                wifi_connect(wanted)
            for r, n in disconnects.items():
                metrics.append(("net_wifi_disconnects_total", {"route": r}, n))
        else:
            metrics += link_metrics(args.iface) if args.iface else []

        if args.role == "cable" or ok:
            ping_iface = args.iface if args.role == "cable" else None
            metrics += measure(route, gateway, ping_iface, args.ping_count)
            if args.speedtest_minutes and \
                    time.time() - last_speed.get(route, 0) >= args.speedtest_minutes * 60:
                last_speed[route] = time.time()
                metrics += speedtest_metrics(route, args, ping_iface)

        ts = int(cycle_start * 1000)
        lines = [fmt(n, l, v, ts) for n, l, v in metrics]
        if args.dry_run:
            print("\n".join(lines), flush=True)
        else:
            pending += lines
            try:
                push(args.vm_url, pending)
                pending = []
            except Exception as e:
                pending = pending[-5000:]
                print(f"[aviso] no pude enviar a {args.vm_url}: {e} (en cola: {len(pending)})",
                      file=sys.stderr, flush=True)
        if args.once:
            return
        time.sleep(max(1, args.interval - (time.time() - cycle_start)))


if __name__ == "__main__":
    main()
