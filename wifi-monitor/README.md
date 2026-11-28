# Monitor de red (cable vs WiFi 2.4 GHz vs WiFi 5 GHz)

Mide al mismo tiempo tres rutas hacia el router e internet, para decidir si el problema
es solo la radio WiFi del router, el puerto/cable, o el proveedor (ISP).

| Ruta | Quién la mide |
|---|---|
| `cable` | El NAS (contenedor `probe-cable`) por su puerto Ethernet |
| `wifi24` / `wifi5` | La laptop con Windows, alternando de banda cada 5 min |

Todo se guarda en el NAS (VictoriaMetrics) y se ve en Grafana. Costo: $0.

## 1. Router de Total Play (FiberHome HG6145F)
De fábrica ya trae **dos redes separadas**: `Totalplay-2.4G-3d18` y `Totalplay-5G-3d18`
(los nombres vienen en la etiqueta de abajo del equipo). No hace falta cambiar nada; solo
confirma en tu celular que siguen llamándose así. Si los cambiaste, usa tus nombres en
`run-wifi.bat`. Panel del router: `http://192.168.100.1`.

### Antes de empezar: anota la fibra (gratis)
Mira las luces de la ONT y anótalas: **LOS** debe estar apagada (si parpadea en rojo, no llega
señal óptica) y **PON** encendida fija. Según el manual del HG6145F, la potencia de recepción
óptica (Rx) va de **-8 a -29 dBm** y la sensibilidad es de -27 a -29 dBm; si el panel la muestra,
anótala y compárala al final. Una Rx cercana a -27 dBm o peor, o que cambia mucho, indica fibra o
conector con problema (reclamo a Totalplay). El manual no dice en qué menú del panel aparece, y el
firmware de Totalplay puede ocultarla.

## 2. NAS (Synology DS223j)
1. Package Center → instala **Container Manager**.
2. Copia esta carpeta `wifi-monitor/` al NAS (por ejemplo a `/volume1/docker/wifi-monitor`).
3. Copia `.env.example` a `.env` y cambia la clave de Grafana. Verifica el nombre de tu
   interfaz (Panel de control → Red); normalmente es `eth0`.
4. Container Manager → Proyecto → Crear → ruta de la carpeta → usa el `docker-compose.yml`.
5. Abre `http://IP_DEL_NAS:3000` (usuario `admin`) → dashboard **Monitor de red**.

## 3. Laptop con Windows (sondas WiFi)
1. Instala [Python 3](https://www.python.org/downloads/) (marca *Add to PATH*).
2. Conéctate una vez a cada una de las dos redes con *Conectar automáticamente* activado
   (el script usa esos perfiles guardados; el nombre del perfil debe ser igual al SSID).
3. Edita `probe\run-wifi.bat`: pon la IP del NAS y confirma los nombres de tus redes.
4. Déjala **cerca del lugar donde falla el WiFi**, conectada a la corriente, y evita que se
   suspenda: `powercfg /change standby-timeout-ac 0` y que cerrar la tapa no haga nada.
5. Doble clic en `run-wifi.bat` y deja la ventana abierta 5–7 días.

> Si dejas la laptop junto al router, el WiFi saldrá perfecto aunque en el resto de la casa no.
> Si tu laptop tiene el WiFi apagado por ahorro de energía, desactívalo en el adaptador.

## 4. Decidir
Tras 5–7 días:

```
python report.py --vm-url http://IP_DEL_NAS:8428 --days 7
```

| Resultado | Qué hacer |
|---|---|
| Cable estable, WiFi con pérdida/jitter/desconexiones | Cambiar de canal; si sigue, comprar AP/router, conectarlo por cable y apagar el WiFi de Total Play |
| Cable también falla | Pedir cambio de equipo a Total Play |
| Todo bien hacia el router pero falla internet | Reclamar al ISP con la evidencia |
| Solo 2.4 falla | Probablemente interferencia: cambia de canal |

## Qué se mide
Pérdida, latencia y jitter al router, 1.1.1.1 y 8.8.8.8; tiempo de DNS (router y 1.1.1.1);
en WiFi, señal, canal, velocidad de enlace y desconexiones; en el puerto cable, caídas del
enlace, velocidad negociada, errores y paquetes descartados.

## Mejoras incluidas

### Velocidad y latencia bajo carga (bufferbloat)
Cada 30 min (`SPEEDTEST_MINUTES`) cada sonda descarga ~25 MB y sube ~10 MB desde Cloudflare y,
mientras tanto, mide el ping. Sección 5 del dashboard: velocidad real y cuánto sube la latencia
cuando la línea está ocupada (ahí aparece el "lag" cuando alguien descarga). Gasta ~1.7 GB al día
por sonda; baja `SPEEDTEST_MINUTES` o ponlo en 0 para desactivarlo. La laptop lo hace una vez
cada 30 min por banda. Si no aparecen datos, mira el registro de la sonda: si Cloudflare rechaza
la prueba verás un aviso ahí.

### Avisos por Telegram
1. En Telegram habla con **@BotFather** → `/newbot` → copia el **token**.
2. Escríbele cualquier mensaje a tu bot nuevo y abre
   `https://api.telegram.org/bot<TOKEN>/getUpdates` para ver tu `chat.id`.
3. Crea un archivo `.env` junto al `docker-compose.yml` (copia `.env.example`) con
   `TELEGRAM_TOKEN` y `TELEGRAM_CHAT_ID`. No subas ese archivo a GitHub.
4. En Container Manager recrea el proyecto (Acción → Compilar o Detener y Iniciar).
5. Prueba: en el contenedor `alerter` ejecuta `python /app/alerter.py --test`.

Avisa cuando: hay pérdida >20 % hasta el router, cuando falla internet con el router bien
(ISP/ONT), cuando el puerto cambia de estado, cuando el WiFi se desconecta solo, y (opcional,
`SPEED_MIN_MBPS`) cuando la descarga baja de un umbral. Avisa también al recuperarse, con la
duración. Si no hay internet, los avisos esperan y salen al volver. Sin token, solo escribe en
el registro del contenedor.

### Medición más fina
En `.env`: `PROBE_INTERVAL=5` y `PING_COUNT=3` miden más seguido (a costa de más CPU en el NAS).
Un corte de menos de unos segundos puede seguir sin verse.

## Siguientes pasos posibles
- Probar la sonda del cable en otro puerto LAN del router para descartar un puerto malo.
- Un latido de 1 ping por segundo para registrar cortes muy cortos con su duración.

## Probar sin NAS
`python probe/probe.py --role cable --iface eth0 --dry-run --once` imprime las métricas.
