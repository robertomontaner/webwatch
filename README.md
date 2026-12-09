# 👁 WebWatch 3.10 para Mac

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

## Descubrir (chollos que puedes publicar) y Monitorizar

**Productos** es solo lo que ya vigilas. **Descubrir** tiene su propia sección en la barra lateral, con dos pestañas: ✨ Descubrir y 🎯 Monitorizar.

### 🥇 Publicables ahora (lo primero de Descubrir)

Lo que puedes subir tú a Chollometro, no lo que ya está:

- **🔁 Vuelve el chollo:** WebWatch recoge los chollos de Amazon más calientes del último año en Chollometro (caducados incluidos) y vigila el precio de esos productos en amazon.es. Cuando el chollo caducó, no hay otro activo y el precio de hoy es igual o menor, sale aquí y te avisa (escritorio y Telegram, una vez por producto).
- **Cómo lo hace sin machacar a nadie:** cada media hora lee 2 páginas de chollos pasados y saca el producto de unos 15; los precios se miran por lotes (una sola búsqueda de amazon.es da el de 12 productos). La lista de productos vigilados crece sola; también entran los chollos pasados de tus intereses.
- **Otras tiendas:** lo mismo con PcComponentes, Carrefour, El Corte Inglés, Lidl y Miravia. El precio se lee de la página de cada producto (unos 10 por vuelta, sin navegador). Se cambian en `radar.yaml` → `comeback.shops`. No entran MediaMarkt, AliExpress ni IKEA (su página no da el precio) ni Fnac o Leroy Merlin (bloquean a los bots).
- **Bajadas libres:** las bajadas de las Ofertas de Amazon ya buscadas en Chollometro y sin chollo activo.
- **Comprobación en Chollometro más segura:** primero lo que WebWatch ya ha leído de Chollometro con ese mismo producto; luego hasta tres búsquedas, de la más concreta a «marca + modelo» (los títulos de Amazon llevan cifras que dejan la búsqueda vacía, y Chollometro rellena con chollos que no tienen que ver: se descartan); cuenta como publicado un chollo vivo con la misma marca y modelo aunque sea otro color; y de los dudosos se sigue el enlace: si llevan al mismo producto de Amazon, está publicado seguro. Lo «libre» se vuelve a buscar cada 6 horas. En «Publicables» solo sale lo ya comprobado.
- **🤖 Prompt:** copia las instrucciones para un agente con tu Chrome (Claude, ChatGPT…): comprueba el precio en la tienda, mira que no esté ya en Chollometro y lo publica con tu cuenta; si algo no cuadra, para y te pregunta. WebWatch no publica nada por sí mismo.
- Se ajusta en `radar.yaml`, apartado `comeback` (grados mínimos, búsquedas, cuántos precios por vuelta). Para no recibir avisos: `comeback.notify: false`.

### ✨ Descubrir (lo busca la app sola)

- **📉 Otras bajadas en amazon.es** (ya publicadas o sin comprobar)**:** cada hora lee las **Ofertas** de tus departamentos (Electrónica, Informática, Hogar y cocina, Coche y moto) y apunta el precio de cada producto. Solo salen las bajadas de verdad: más barato que nunca según el historial de WebWatch, o un 25 % menos que su precio mediano. Y solo con buenas opiniones (4★ o más y 50 opiniones o más).
- **🔥 Arrasa en Chollometro:** chollos de más de 300° de las últimas 48 horas.
- **📈 Sube en ventas en amazon.es:** cada 3 horas lee **Más vendidos**; salen los productos que ganan puestos o entran en el top 20.
- **Aviso al momento** (escritorio y Telegram): solo un 💥 *posible error de precio* (la mitad de su precio mediano, o un 70 % menos que el recomendado) con buenas opiniones y sin chollo activo en Chollometro.
- Botones: *Vigilar* (pasa a Vigilando) y *No me interesa*.
- **🔗 Enlace y 🤖 Prompt** en cada producto (también en los chollos de Chollometro): copian el enlace, o las instrucciones para que un agente con tu Chrome compruebe el chollo y lo publique en Chollometro.
- **«ya está publicado»:** si la búsqueda en Chollometro no lo encontró pero ya está, márcalo; manda sobre la comprobación automática y no te avisa de él. «deshacer» quita la marca.
- **Filtros a la izquierda:** qué (bajadas, Chollometro, sube en ventas), tipo de producto, precio y estado en Chollometro, con el número de cada uno, y ordenar por precio o bajada.

### 🎯 Monitorizar (tus intereses)

- **Es la función principal:** tus búsquedas guardadas se repiten solas **cada 2 horas** en amazon.es, Chollometro y otras tiendas (PcComponentes, MediaMarkt, Miravia, Lidl e IKEA). Las tiendas se cambian en `radar.yaml` → `monitor.shops`. No entran Carrefour, Fnac, Decathlon ni Worten (bloquean el buscador) ni El Corte Inglés (no se puede leer).
- **Libre o ya publicado:** cada resultado se comprueba en Chollometro (unos 10 por vuelta, primero bajadas y novedades). Un parecido de título solo cuenta dentro de la misma tienda; de otra tienda, solo si es la misma marca y modelo.
- **Novedades y avisos:** lo que aparece nuevo y las bajadas se marcan en el panel (🆕, 📉). A Telegram solo va lo muy interesante: una bajada del 15 % o más que no esté publicada, o un precio por debajo de tu máximo. ✨ Descubrir ya no manda avisos.
- Escribe lo que quieres seguir («consola nintendo switch 2», «aspiradora robot») y pulsa **Buscar y seguir**: lo busca al momento en amazon.es y en Chollometro y queda guardado como interés. Lo que buscabas antes también aparece aquí; quita lo que no quieras con ✕ o páusalo con ⏸.
- **Solo lo relevante:** coge los 20 primeros resultados de amazon.es (sin patrocinados) y quita lo que cuesta mucho menos que lo normal para esa búsqueda (si buscas una consola, fuera los juegos, mandos y fundas). Con ⚙️ pones palabras a excluir y un precio mínimo o máximo. «No es esto» quita un resultado.
- **Vigilar** en cada resultado lo pasa a Vigilando en amazon.es. Un chollo de Chollometro también, si es de Amazon (se sigue su enlace para sacar el producto); de otras tiendas (AliExpress, Fnac…) no se puede.
- **Filtros a la izquierda:** interés, dónde (amazon.es o Chollometro), tienda, estado (ha bajado, vigilando) y precio, y ordenar por precio o bajada.
- El radar repite cada interés **cada 6 horas** y te avisa en el escritorio y en Telegram cuando algo **baja un 5 %** de lo que costaba, cuando baja de tu precio máximo o cuando sale un chollo nuevo en Chollometro.
- Los ajustes están en `radar.yaml` (Ajustes → Abrir carpeta), apartados `amazon`, `monitor` y `discover`. Para no recibir nada del radar en Telegram: `notify_telegram: false`.

### Cómo lee las webs

- amazon.es se lee con el navegador del bot, en segundo plano y con pausas. Chollometro, por RSS y con su buscador.
- **Si una web bloquea** (captcha, demasiadas peticiones o un reto anti-bot), esa fuente se pausa sola hasta el día siguiente y te avisa. Nunca intenta saltarse el bloqueo.
- WebWatch nunca publica nada en Chollometro.
- **Vista previa:** los enlaces ↗ se abren en una ventanita encima del panel, con «Abrir en el navegador» y «Cerrar» (o Esc).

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
