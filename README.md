# 👁 WebWatch 3.6 para Mac

Vigila páginas web y te avisa cuando cambian: el estado de la obra de tu piso, ofertas en Amazon o AliExpress, stock... Funciona **sin IA**: solo aplica las reglas que tú le pones. Todo se queda en tu Mac.

## Instalar (como cualquier app de Mac)

**Opción A · descarga el .dmg (recomendada)**
1. Descarga el último `WebWatch-<versión>.dmg` de [Releases](https://github.com/robertomontaner/webwatch/releases/latest).
2. Ábrelo y **arrastra WebWatch a Aplicaciones**.
3. Abre WebWatch desde Aplicaciones o Launchpad. La primera vez macOS dirá que no puede comprobar la app: Ajustes del Sistema → Privacidad y seguridad → «Abrir igualmente» (o clic derecho → Abrir). Después te saluda y se prepara sola (1-3 min) y te avisa con una notificación.

También puedes crear el .dmg en tu Mac con `bash crear-dmg.sh` (la primera vez macOS pide permiso para que Terminal controle el Finder, para colocar el fondo y los iconos: acepta).

**Opción B · sin .dmg:** arrastra `WebWatch.app` de la carpeta descomprimida a Aplicaciones. Si macOS la bloquea, ejecuta `bash ~/Downloads/WebWatch/firmar.sh`.

Si abres la app desde el .dmg o desde Descargas, te ofrece copiarse ella sola a Aplicaciones.

**Para actualizar:** WebWatch mira cada pocas horas si hay versión nueva en GitHub y te avisa (notificación, aviso en el panel y en el menú 👁). Pulsa **Actualizar**: se descarga, comprueba que es WebWatch, se cierra unos segundos y se abre ya actualizada. También en Ajustes → Actualizaciones → «Buscar ahora», o en el menú WebWatch → «Buscar actualizaciones…». Nunca se instala sin que pulses. Tus webs, ajustes e historial se conservan. (A mano también vale: arrastra la versión nueva a Aplicaciones y elige «Reemplazar».)

**Si macOS dice que no puede abrirla:** ve a Ajustes del Sistema → Privacidad y seguridad → «Abrir igualmente», o ejecuta `firmar.sh`. Con el .dmg creado en tu propio Mac no debería pasar.

## Dónde verlo

- **Ventana:** dos secciones. **Páginas** reúne las webs que vigilas por cambios o palabras; **Productos**, los precios (con su variación y un gráfico). Haz clic en cualquiera para ver el detalle y su historial.
- **Productos y sus precios** se guardan en `productos.db`. Al pasar a la 3.0, los vigilantes de precio que tenías se mueven solos a Productos, con su historial; antes se hace una copia en `backups/`. Para deshacerlo: `webwatch.py migrate --revert`.
- **Barra de menús (👁):** muestra las últimas alertas (clic para abrir la web), un botón para revisar ahora, otro para pausar y acceso al CSV. Mientras revisa, enseña qué está haciendo. Si cierras la ventana, la app sigue aquí.
- **Dock:** muestra un número rojo con las alertas sin ver. Con clic derecho tienes «Revisar ahora» y «Añadir web».
- **Menús de arriba:** Archivo (⌘N añadir, ⌘R revisar), Visualización (⌘1 Páginas, ⌘2 Productos, ⌘3 Historial, ⌘4 Ajustes), Ajustes (⌘,) y los demás menús habituales de un Mac.

## Qué puede vigilar

| Tipo | Ejemplo | Cuándo te avisa |
|---|---|---|
| 🔄 Cambios | greenquart.com/estado-obra.php | Cuando cambia el texto (o la zona que elijas). Te dice qué se añadió y qué se quitó. |
| 🏷️ Precio | Producto de Amazon, AliExpress u otra tienda | Si baja de X €, si baja un X %, si marca su mínimo histórico, si vuelve el stock, o con cualquier cambio |
| 🔎 Palabras | «agotado», «plazas disponibles» | Cuando aparece o desaparece una palabra |

Pega el enlace y pulsa **Probar lectura** para ver qué lee el bot antes de guardar. La primera lectura de cada web es la referencia y no genera aviso.

## Cuándo revisa

Al encender el Mac, WebWatch puede abrir la ventana, quedarse solo en la barra de menús o no abrirse (Ajustes → Al encender el Mac).


Cada 10 minutos, macOS lanza WebWatch y este revisa solo las webs a las que les toca, según su frecuencia (la general o la de cada web). Las revisiones que se perdieron se hacen así:

- **Mac dormido:** al despertar.
- **Mac apagado:** al encenderlo e iniciar sesión.
- **Sin internet:** espera a que vuelva la conexión, sin dar error.
- **Web que ha fallado:** la reintenta a los 30 minutos.

Con el Mac dormido no puede revisar.

## Avisos y registros

- **Notificación del Mac.** Al pulsarla se abre la web. La primera vez macOS te pide permiso para WebWatch.
- **Horas de silencio.** En Ajustes eliges un horario sin notificaciones; en Telegram llegan sin sonar.
- **Captura.** En las opciones avanzadas de cada web puedes pedir una captura de la página cuando avise (se guarda en `capturas/` y se manda por Telegram).
- **Telegram.** Los pasos están dentro de Ajustes. Además puedes escribirle al bot: `/estado`, `/revisar` (o `/revisar 2`), `/objetivo 2 49,99` y `/pausa`. El token se guarda en el Llavero del Mac.
- **CSV.** `observaciones.csv` guarda una fila por cada observación (fecha, web, estado, valor, precio, stock, título, detalle). Usa el separador `;` para que las hojas de cálculo en español lo abran bien; lo puedes cambiar en Ajustes.
- **Copia de tus webs.** Ajustes → Exportar guarda la lista en Descargas; Importar la carga en otro Mac.

Todo está en `~/Library/Application Support/WebWatch/`. Para abrir esa carpeta: Ajustes → Abrir carpeta.

## Descubrir en amazon.es (Productos → ✨ Descubrir)

Para encontrar cosas antes de que nadie las publique, WebWatch mira directamente amazon.es:

- **Qué lee:** cada hora, las **Ofertas** de tus departamentos (Electrónica, Informática, Hogar y cocina, Coche y moto). Cada 3 horas, **Más vendidos** y **Novedades** de esas categorías. Lo hace con el navegador del bot, en segundo plano y con pausas: unas 12 páginas cada 3 horas. Si Amazon pide un captcha, se pausa hasta el día siguiente y te avisa; nunca intenta saltárselo.
- **Historial propio:** cada producto se apunta con su precio cada vez que se ve. Así WebWatch sabe cuándo algo está más barato que nunca, aunque Amazon no lo diga.
- **Señales:**
  - 💥 *Error de precio*: la mitad o menos de su precio mediano, o un 70 % menos que el recomendado.
  - 📉 *Bajada*: por debajo del mínimo que ha visto WebWatch.
  - 💸 *Descuento*: 30 % o más.
  - ⚡ *Flash*: oferta flash o por tiempo limitado.
  - 📈 *Sube en ventas*: gana puestos en Más vendidos o entra en el top 20.
  - 🆕 *Novedad*.
  - ❤️ *Te puede gustar*.
- **❤️ Te puede gustar:** sale de lo que buscas en 🔎 Buscar (cada búsqueda se guarda en tu Mac), tus alertas y lo que vigilas. «No me interesa» le enseña lo contrario. Arriba ves las palabras que más pesan.
- **Nota (0-100):** descuento, señales, lo que encaja contigo y las opiniones. Por defecto lo mejor sale arriba.
- **Chollometro:** en cada vuelta se buscan en Chollometro los mejores aún sin comprobar (🥇 *Libre* o 🔥 *Ya publicado*). También puedes pulsar «¿Está en Chollometro?» o «¿Sigue libre?».
- **Aviso al momento** (escritorio y Telegram): un 💥 error de precio, o algo que te gusta cuando baja. Solo si está libre en Chollometro y el vendedor tiene opiniones. Una vez por producto; vuelve a avisar si baja otro 10 %.
- **Botones:** *Vigilar* (pasa a Vigilando en amazon.es) y *No me interesa*. Los dos se ven en «Vigilados y descartados».
- Departamentos, listas y umbrales se cambian en `radar.yaml`, apartado `amazon`. Para apagarlo, `enabled: false`.

## Radar de chollos (Productos → 🥇 Para publicar)

WebWatch también lee las webs de chollos y te deja en **Productos** lo que puedes publicar tú:

- **🥇 Para publicar:** lo que está caliente en mydealz o hotukdeals y aún no tiene chollo activo en Chollometro: lo que puedes publicar tú antes que nadie. Cada candidato nuevo de fuera se busca en Chollometro en la misma vuelta (mientras se busca pone «⏳ Comprobando…»; después, «🥇 Libre»). Por defecto se ordena por *Prioridad*: lo más reciente y lo que sube más rápido arriba.
- **⏳ Próxima bajada:** lo que ya tiene un chollo activo en Chollometro o salió allí. No es momento de publicarlo; vigílalo y te aviso cuando en amazon.es baje de su mejor precio.
- **Aviso al momento:** cuando entra en «Para publicar» algo publicado fuera hace menos de 6 horas y caliente (por encima de los grados mínimos de su web, 300°/h o más, o 🚀 *Despega*), te llega un aviso en el escritorio y en Telegram con el precio, la temperatura y los enlaces a la Amazon de la oferta, a amazon.es y al chollo. Una sola vez por producto, como mucho 5 por vuelta. Se cambia en `radar.yaml`, `publish`.
- **¿Sigue libre?:** vuelve a buscarlo en Chollometro en el momento, justo antes de publicarlo. Si ya lo ha subido alguien, pasa a «Próxima bajada». WebWatch nunca publica nada en Chollometro: eso lo haces tú.

- **De dónde salen:** los chollos que están subiendo en **mydealz** (Alemania), **hotukdeals** (Reino Unido) y **Chollometro**, por RSS, cada 20-30 minutos. Solo los de Amazon y de tus categorías (tecnología, hogar y limpieza, coche).
- **Cómo llega a Amazon.es:** el enlace del chollo lleva el ASIN; con él se crea el candidato con `amazon.es/dp/ASIN`. No se pide nada a Amazon hasta que lo vigilas. Los vistos en otra Amazon salen como «sin comprobar en amazon.es».
- **Vista en tabla:** foto, título, de qué Amazon viene, dónde se descubrió, temperatura, qué hay en Chollometro y precio. A la izquierda, filtros por bloques como en una tienda (tipo, método, web, tienda y estado en Chollometro, con el número de cada uno) y arriba, ordenar por precio, grados, velocidad, cercanía al objetivo o lo más reciente.
- **🔔 Aviso a:** el precio objetivo. Si lo vigilas, te aviso cuando en amazon.es baje a ese precio o menos. Sale del chollo más barato que tuvo en Chollometro; si no tuvo ninguno, del precio del chollo de fuera pasado a euros.
- **Métodos de descubrimiento:** 🌍 *Caliente fuera* (sale en mydealz o hotukdeals), 🇪🇸 *Ya fue chollo en España* (está o estuvo en Chollometro), ⚡ *Sube rápido* (gana 300° o más por hora desde que se publicó), 🚀 *Despega* (pillado en la lista de nuevos subiendo deprisa, antes de llegar a «hot»), 💸 *Gran descuento* (40 % o más por debajo del precio de referencia de la web), 📉 *Mínimo histórico* (el título dice Bestpreis, lowest price, mínimo histórico…), 🌐 *En varios países* (chollo en dos webs o más), 🔎 *Lo buscaste* y 🔔 *Alerta*. Los umbrales se cambian en `radar.yaml`, `methods`.
- **🔔 Alertas:** en Buscar, «Guardar como alerta» hace que el radar repita esa búsqueda cada 6 horas y traiga al radar los chollos de Amazon nuevos (de los últimos 3 días y sin caducar), con aviso en el escritorio y en Telegram. Se pausan o borran desde la misma pantalla.
- **Buscador (Productos → 🔎 Buscar):** escribe lo que buscas («aspirador portátil», «Dyson V15») y lo busca a la vez en Chollometro, mydealz y hotukdeals, chollos activos y pasados. Para Alemania y Reino Unido traduce la búsqueda al alemán y al inglés con el **traductor de macOS, sin conexión** (🍎; necesita macOS 26 y los idiomas descargados en Ajustes del Sistema → General → Idioma y región → Idiomas de traducción). Si no está, usa un diccionario de palabras de producto (📖; amplíalo en `radar.yaml` → `search.dictionary`). Puedes corregir el texto antes de repetir, y se quitan los resultados que no tienen que ver con lo buscado. Los de Amazon se añaden al radar con un clic.
- **Vista previa:** los enlaces ↗ (el chollo, Chollometro, la Amazon de la oferta y amazon.es) se abren en una ventanita encima del panel, con «Abrir en el navegador» y «Cerrar» (o Esc). Cada candidato enlaza a la Amazon del país del chollo y a amazon.es, para comparar precios a ojo.
- **Comprobación en Chollometro:** cada candidato se busca por su título en Chollometro (una vez cada 2 días, hasta 10 por hora). Se guardan los chollos parecidos con su precio, grados, fecha y si caducaron. Estado: *Sin chollo*, *Chollos pasados* (con el mínimo) o *Activo ahora* (hay uno vigente: no es momento de publicarlo).
- **Precio objetivo:** el más bajo al que fue chollo en Chollometro; si no hay, el de mydealz/hotukdeals pasado a euros (orientativo). El que pongas tú nunca se cambia.
- **Botones:** *Vigilar* (pasa a Vigilando y avisa al llegar al objetivo o a su mínimo), *Ahora no* (sale de la lista, pero vuelve si aparece en otro chollo) y *Nunca* (no vuelve aunque salga en más chollos). Los dos últimos se pueden deshacer en Descartados. Con **↻ Actualizar radar** no esperas a la siguiente vuelta.
- **Ajustes:** categorías, palabras clave, umbrales de grados y frecuencias en `radar.yaml` (Ajustes → Abrir carpeta).
- **Si una web bloquea** (demasiadas peticiones o un reto anti-bot), esa fuente se pausa sola hasta el día siguiente y te avisa. Nunca intenta saltarse el bloqueo.

## Amazon y AliExpress

- **Lectura:** WebWatch reconoce las dos tiendas y saca solo el precio, el título y el stock, sin selector.
- **Navegador:** usa tu Google Chrome con un perfil aparte, así que tu Chrome no se toca. Si no tienes Chrome, el instalador descarga Chromium.
- **Captcha:** si una tienda pide captcha, te avisa una vez (notificación y Telegram) y verás el botón **Resolver**. Se abre el navegador del bot, lo resuelves y cierras la ventana: al cerrarla revisa enseguida esa tienda. Mientras no lo resuelvas, solo lo reintenta cada 6 horas (insistir hace que la tienda desconfíe más). En ese navegador también puedes aceptar cookies o elegir país.
- **Frecuencia:** mínimo cada 2 horas (la app no deja menos en estas tiendas). Amazon no permite el acceso automatizado en sus condiciones de uso; con una frecuencia baja y para uso personal (como hacen Keepa o CamelCamelCamel) normalmente no pasa nada, pero pueden bloquear.

## Problemas frecuentes

- **«No se puede abrir porque es de un desarrollador no identificado»:** ejecuta `bash ~/Downloads/WebWatch/firmar.sh` (paso 2 de la instalación).
- **No veo notificaciones:** ve a Ajustes del Sistema → Notificaciones y activa «WebWatch».
- **«No encuentro el precio»:** en Opciones avanzadas pulsa **🎯 Elegir en la página**: se abre la página y haces clic en el precio.
- **Una web carga en blanco:** en Opciones avanzadas, cambia «Cómo leer la página» a «Navegador del bot».
- **Registro técnico:** menú Ayuda → Ver registro técnico.

## firmar.sh

```
bash firmar.sh                       # quita la cuarentena y firma en local (gratis, para tu Mac)
bash firmar.sh /Applications/WebWatch.app "Developer ID Application: Nombre (TEAMID)"
```

La firma local basta para tu Mac. Para pasarle la app a otras personas sin avisos hace falta una cuenta de Apple Developer y notarizarla; los comandos están en el propio script.

## Publicar una versión nueva (para quien mantiene el repo)

1. Sube el número en `WebWatch.app/Contents/Resources/app/VERSION` y en `WebWatch.app/Contents/Info.plist` (los dos iguales).
2. Commit y push a `main`.

GitHub Actions (`.github/workflows/release.yml`) ve que cambió `VERSION`, crea `WebWatch-<versión>.dmg` en un Mac de GitHub y lo publica en Releases como `v<versión>`. Si esa release ya existe, no hace nada. Si los dos números no coinciden, falla y avisa. También se puede lanzar a mano desde la pestaña Actions → «Release DMG» → Run workflow.

## Desinstalar

Haz doble clic en **Desinstalar.command**. Antes de borrar tus datos te pregunta.
