#!/usr/bin/env python3
"""
WebWatch - app nativa de macOS.
  · Ventana propia con el panel (WKWebView)
  · Icono en la barra de menús con las últimas alertas
  · Icono en el Dock con contador de alertas y menú (clic derecho)
  · Menús superiores: WebWatch, Archivo, Edición, Visualización, Ventana, Ayuda
Al cerrar la ventana la app sigue en la barra de menús (y desaparece del Dock).
"""
import fcntl
import json
import os
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import webwatch as ww  # noqa: E402

import objc  # noqa: E402
from AppKit import (  # noqa: E402
    NSApplication, NSApplicationActivationPolicyAccessory, NSApplicationActivationPolicyRegular,
    NSBackingStoreBuffered, NSButton, NSImage, NSMenu, NSMenuItem, NSStatusBar, NSTextField, NSVariableStatusItemLength,
    NSView, NSWindow, NSWorkspace,
)
from Foundation import NSBundle, NSMakeRect, NSMakeSize, NSObject, NSTimer, NSURL, NSURLRequest  # noqa: E402
from PyObjCTools import AppHelper  # noqa: E402
from WebKit import WKWebView, WKWebViewConfiguration  # noqa: E402

try:  # notificaciones nativas (clic = abre la web). Si no están, se usa el método antiguo.
    import UserNotifications as UN  # noqa: E402
except ImportError:
    UN = None

URL = f"http://127.0.0.1:{ww.PORT}/?app=1"
CMD, SHIFT, OPT = 1 << 20, 1 << 17, 1 << 19
DELEGATE = None


def app():
    return NSApplication.sharedApplication()


def short(s, n=44):
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


def ago(t):
    try:
        d = time.time() - ww.ts(t)
    except Exception:  # noqa: BLE001
        return "nunca"
    if d < 60:
        return "ahora mismo"
    if d < 3600:
        return f"hace {int(d // 60)} min"
    if d < 86400:
        return f"hace {int(d // 3600)} h"
    return f"hace {int(d // 86400)} d"


def start_server():
    if ww.ping():
        return
    threading.Thread(target=ww.serve_forever, kwargs={"idle": False}, daemon=True).start()
    for _ in range(50):
        if ww.ping():
            return
        time.sleep(0.1)


SAFARI_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) "
             "Version/17.0 Safari/605.1.15")


class Preview(NSObject):
    """Vista previa: una hoja encima de la ventana del panel con la página (chollo, Amazon…).
    Las webs de chollos no dejan meterse en un iframe; en una vista web propia sí se ven."""

    def init(self):
        self = objc.super(Preview, self).init()
        self.sheet = None
        self.web = None
        self.label = None
        self.url = None
        self.parent = None
        return self

    @objc.python_method
    def build(self, w, h):
        S = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(0, 0, w, h), 1 | 8, NSBackingStoreBuffered, False)
        S.setReleasedWhenClosed_(False)
        S.setTitle_("Vista previa")
        cv = S.contentView()
        bar = NSView.alloc().initWithFrame_(NSMakeRect(0, h - 44, w, 44))
        bar.setAutoresizingMask_(2 | 8)  # ancho variable, pegada arriba
        x = w - 12
        for title, action, key in (("Cerrar", "close:", "\x1b"), ("Abrir en el navegador", "openBrowser:", "")):
            b = NSButton.buttonWithTitle_target_action_(title, self, action)
            b.sizeToFit()
            bw = b.frame().size.width
            x -= bw
            b.setFrame_(NSMakeRect(x, 8, bw, 28))
            b.setAutoresizingMask_(1)  # pegado a la derecha
            if key:
                b.setKeyEquivalent_(key)
            bar.addSubview_(b)
            x -= 8
        back = NSButton.buttonWithTitle_target_action_("◀", self, "goBack:")
        back.setFrame_(NSMakeRect(10, 8, 36, 28))
        bar.addSubview_(back)
        self.label = NSTextField.labelWithString_("")
        self.label.setFrame_(NSMakeRect(54, 13, x - 62, 18))
        self.label.setAutoresizingMask_(2)
        self.label.setLineBreakMode_(4)  # «…» al final
        bar.addSubview_(self.label)
        cv.addSubview_(bar)
        conf = WKWebViewConfiguration.alloc().init()
        self.web = WKWebView.alloc().initWithFrame_configuration_(NSMakeRect(0, 0, w, h - 44), conf)
        self.web.setAutoresizingMask_(2 | 16)
        self.web.setCustomUserAgent_(SAFARI_UA)
        self.web.setNavigationDelegate_(self)
        self.web.setUIDelegate_(self)
        cv.addSubview_(self.web)
        self.sheet = S

    @objc.python_method
    def show(self, url, parent):
        """parent: ventana del panel (si está visible, la vista previa sale como hoja encima)."""
        self.url = url
        if parent is not None and parent.isVisible():
            f = parent.frame().size
            w, h = max(700, f.width - 80), max(500, f.height - 70)
        else:
            w, h = 1150, 780
        if self.sheet is None:
            self.build(w, h)
        else:
            self.sheet.setContentSize_(NSMakeSize(w, h))
        self.label.setStringValue_(url)
        self.web.loadRequest_(NSURLRequest.requestWithURL_(NSURL.URLWithString_(url)))
        if self.sheet.isVisible():
            return
        self.parent = parent if parent is not None and parent.isVisible() else None
        if self.parent is not None:
            self.parent.beginSheet_completionHandler_(self.sheet, None)
        else:
            self.sheet.center()
            self.sheet.makeKeyAndOrderFront_(None)
        app().activateIgnoringOtherApps_(True)

    def close_(self, sender):
        if self.sheet is None:
            return
        if self.parent is not None:
            self.parent.endSheet_(self.sheet)
        self.sheet.orderOut_(None)
        self.parent = None
        self.web.loadHTMLString_baseURL_("", None)  # para que no siga sonando ni cargando

    def openBrowser_(self, sender):
        cur = self.web.URL() if self.web is not None else None
        url = cur.absoluteString() if cur is not None else self.url
        if url:
            NSWorkspace.sharedWorkspace().openURL_(NSURL.URLWithString_(url))
        self.close_(sender)

    def goBack_(self, sender):
        if self.web is not None and self.web.canGoBack():
            self.web.goBack()

    def webView_didFinishNavigation_(self, web, nav):
        t, u = web.title(), web.URL()
        host = u.host() if u is not None else ""
        self.label.setStringValue_(f"{host} · {t}" if t else host or "")

    def webView_didFailProvisionalNavigation_withError_(self, web, nav, err):
        print("Vista previa: no carga:", err.localizedDescription(), flush=True)
        self.label.setStringValue_(f"No se ha podido cargar: {err.localizedDescription()}")

    def webView_didFailNavigation_withError_(self, web, nav, err):
        print("Vista previa: error:", err.localizedDescription(), flush=True)

    def webView_createWebViewWithConfiguration_forNavigationAction_windowFeatures_(self, web, conf, action, feats):
        # los enlaces que abren pestaña nueva se cargan en la misma vista previa
        if action.request() is not None:
            web.loadRequest_(action.request())
        return None


class AppDelegate(NSObject):

    # ------------------------------------------------------------ ciclo de vida
    def applicationDidFinishLaunching_(self, note):
        self.win = None
        self.web = None
        self.running = False
        self.unseen = 0
        self.preview = Preview.alloc().init()
        ww.PREVIEW = lambda url: AppHelper.callAfter(self.open_preview, url)
        start_server()
        icon = NSImage.alloc().initWithContentsOfFile_(str(ww.BASE / "icon.icns"))
        if icon is not None:
            app().setApplicationIconImage_(icon)
        self.build_main_menu()
        self.status = NSStatusBar.systemStatusBar().statusItemWithLength_(NSVariableStatusItemLength)
        self.status_menu = NSMenu.alloc().init()
        self.status_menu.setAutoenablesItems_(False)
        self.status_menu.setDelegate_(self)  # se refresca al abrirlo (paso actual de la revisión)
        self.status.setMenu_(self.status_menu)
        self.dock_menu = NSMenu.alloc().init()
        self.dock_menu.setAutoenablesItems_(False)
        self.sig = None
        self.un_ok = False
        self.setup_notifications()
        self.refresh_(None)
        self.timer = NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            15.0, self, "refresh:", None, True)
        self.qtimer = NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            2.0, self, "drainNotifications:", None, True)
        threading.Thread(target=ww.telegram_loop, daemon=True).start()  # comandos /estado, /revisar…
        threading.Thread(target=ww.update_loop, daemon=True).start()  # ¿hay versión nueva en GitHub?
        ww.ON_QUIT = lambda: self.performSelectorOnMainThread_withObject_waitUntilDone_("quitForUpdate:", None, False)
        if "--background" not in sys.argv:
            self.showWindow_(None)

    def applicationShouldHandleReopen_hasVisibleWindows_(self, sender, flag):
        self.showWindow_(None)
        return True

    def applicationShouldTerminateAfterLastWindowClosed_(self, sender):
        return False

    def applicationDockMenu_(self, sender):
        return self.dock_menu

    def menuWillOpen_(self, menu):
        self.sig = None
        self.refresh_(None)

    # ------------------------------------------------------------ notificaciones nativas
    @objc.python_method
    def setup_notifications(self):
        if UN is None:
            return
        try:
            c = UN.UNUserNotificationCenter.currentNotificationCenter()
            c.setDelegate_(self)

            def done(granted, err):
                self.un_ok = bool(granted)
            c.requestAuthorizationWithOptions_completionHandler_(1 << 1 | 1 << 2, done)  # sonido + aviso
        except Exception as e:  # noqa: BLE001
            print("Notificaciones nativas no disponibles:", e, flush=True)

    def userNotificationCenter_willPresentNotification_withCompletionHandler_(self, center, note, handler):
        handler(1 << 1 | 1 << 4)  # mostrarla aunque la app esté delante (sonido + banner)

    def userNotificationCenter_didReceiveNotificationResponse_withCompletionHandler_(self, center, resp, handler):
        url = resp.notification().request().content().userInfo().get("url")
        if url:
            NSWorkspace.sharedWorkspace().openURL_(NSURL.URLWithString_(url))
        else:
            self.show()
        handler()

    def drainNotifications_(self, timer):
        q = ww.NOTIFY_QUEUE
        if not q.exists() or q.stat().st_size == 0:
            return
        tmp = q.with_suffix(".sending")
        try:
            os.replace(q, tmp)
            items = [json.loads(x) for x in tmp.read_text().splitlines() if x.strip()]
            tmp.unlink()
        except (OSError, ValueError):
            return
        for it in items:
            self.post(it.get("title", "WebWatch"), it.get("message", ""), it.get("url"))

    @objc.python_method
    def post(self, title, message, url=None):
        if UN is not None and self.un_ok:
            try:
                ct = UN.UNMutableNotificationContent.alloc().init()
                ct.setTitle_(title)
                ct.setBody_(message)
                ct.setSound_(UN.UNNotificationSound.defaultSound())
                ct.setUserInfo_({"url": url or ""})
                req = UN.UNNotificationRequest.requestWithIdentifier_content_trigger_(
                    f"ww-{time.time()}", ct, None)
                UN.UNUserNotificationCenter.currentNotificationCenter().addNotificationRequest_withCompletionHandler_(
                    req, None)
                return
            except Exception as e:  # noqa: BLE001
                print("Notificación nativa falló:", e, flush=True)
        ww.notify_legacy(title, message, url)

    def windowWillClose_(self, note):
        app().setActivationPolicy_(NSApplicationActivationPolicyAccessory)

    # ------------------------------------------------------------ utilidades
    @objc.python_method
    def mi(self, title, action=None, key="", mods=None, target=None, chain=False, enabled=True, obj=None):
        it = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, action, key)
        if action and not chain:
            it.setTarget_(target if target is not None else self)
        if mods is not None:
            it.setKeyEquivalentModifierMask_(mods)
        if obj is not None:
            it.setRepresentedObject_(obj)
        it.setEnabled_(enabled)
        return it

    @objc.python_method
    def open_preview(self, url):
        if self.win is None or not self.win.isVisible():
            self.show()
        self.preview.show(url, self.win)

    @objc.python_method
    def js(self, code):
        if self.web is not None:
            self.web.evaluateJavaScript_completionHandler_(code, None)

    @objc.python_method
    def show(self, tab=None):
        """Muestra la ventana (y el icono del Dock). tab: webs|prod|hist|set|add"""
        A = app()
        A.setActivationPolicy_(NSApplicationActivationPolicyRegular)
        if self.win is None:
            self.win = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
                NSMakeRect(0, 0, 1180, 780), 1 | 2 | 4 | 8, NSBackingStoreBuffered, False)
            self.win.setTitle_("WebWatch")
            self.win.setReleasedWhenClosed_(False)
            self.win.setMinSize_(NSMakeSize(760, 540))
            self.win.setDelegate_(self)
            self.win.center()
            self.win.setFrameAutosaveName_("WebWatchMain")
            conf = WKWebViewConfiguration.alloc().init()
            self.web = WKWebView.alloc().initWithFrame_configuration_(self.win.contentView().bounds(), conf)
            self.web.setAutoresizingMask_(2 | 16)
            self.win.contentView().addSubview_(self.web)
            self.web.loadRequest_(NSURLRequest.requestWithURL_(NSURL.URLWithString_(URL + ("#" + tab if tab else ""))))
        elif tab == "add":
            self.js("window.openDlg&&openDlg()")
        elif tab == "upd":
            self.js("window.gotoTab&&gotoTab('set');window.checkUpd&&checkUpd(true)")
        elif tab:
            self.js(f"window.gotoTab&&gotoTab('{tab}')")
        self.win.makeKeyAndOrderFront_(None)
        A.activateIgnoringOtherApps_(True)

    @objc.python_method
    def set_status_icon(self):
        btn = self.status.button()
        alert = self.unseen > 0
        img = None
        if hasattr(NSImage, "imageWithSystemSymbolName_accessibilityDescription_"):
            for name in (["eye.trianglebadge.exclamationmark", "exclamationmark.circle"] if alert else ["eye"]):
                img = NSImage.imageWithSystemSymbolName_accessibilityDescription_(name, "WebWatch")
                if img is not None:
                    break
        count = f" {self.unseen}" if alert else ""
        if img is not None:
            img.setTemplate_(True)
            btn.setImage_(img)
            btn.setImagePosition_(2)  # imagen a la izquierda del texto
            btn.setTitle_(count)
        else:
            btn.setTitle_("👁" + count)
        btn.setToolTip_(f"WebWatch · {self.unseen} alertas sin ver" if alert else "WebWatch")

    @objc.python_method
    def build_main_menu(self):
        A = app()
        main = NSMenu.alloc().init()

        def sub(title):
            item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, None, "")
            m = NSMenu.alloc().initWithTitle_(title)
            item.setSubmenu_(m)
            main.addItem_(item)
            return m

        sep = NSMenuItem.separatorItem
        m = sub("WebWatch")
        m.addItem_(self.mi("Acerca de WebWatch", "orderFrontStandardAboutPanel:", target=A))
        m.addItem_(self.mi("Buscar actualizaciones…", "checkUpdates:"))
        m.addItem_(sep())
        m.addItem_(self.mi("Ajustes…", "openSettings:", ","))
        m.addItem_(sep())
        m.addItem_(self.mi("Ocultar WebWatch", "hide:", "h", target=A))
        m.addItem_(self.mi("Ocultar otros", "hideOtherApplications:", "h", mods=CMD | OPT, target=A))
        m.addItem_(self.mi("Mostrar todo", "unhideAllApplications:", target=A))
        m.addItem_(sep())
        m.addItem_(self.mi("Salir de WebWatch", "terminate:", "q", target=A))

        m = sub("Archivo")
        m.addItem_(self.mi("Añadir web…", "addWatch:", "n"))
        m.addItem_(self.mi("Revisar ahora", "runNow:", "r"))
        m.addItem_(sep())
        m.addItem_(self.mi("Abrir CSV de observaciones", "openCSV:"))
        m.addItem_(self.mi("Abrir carpeta de datos", "openFolder:"))
        m.addItem_(sep())
        m.addItem_(self.mi("Cerrar ventana", "performClose:", "w", chain=True))

        m = sub("Edición")  # necesario para copiar/pegar en los campos del panel
        m.addItem_(self.mi("Deshacer", "undo:", "z", chain=True))
        m.addItem_(self.mi("Rehacer", "redo:", "Z", chain=True))
        m.addItem_(sep())
        m.addItem_(self.mi("Cortar", "cut:", "x", chain=True))
        m.addItem_(self.mi("Copiar", "copy:", "c", chain=True))
        m.addItem_(self.mi("Pegar", "paste:", "v", chain=True))
        m.addItem_(self.mi("Seleccionar todo", "selectAll:", "a", chain=True))

        m = sub("Visualización")
        m.addItem_(self.mi("Páginas", "showWebs:", "1"))
        m.addItem_(self.mi("Productos", "showProducts:", "2"))
        m.addItem_(self.mi("Historial", "showHistory:", "3"))
        m.addItem_(self.mi("Ajustes", "openSettings:", "4"))
        m.addItem_(sep())
        m.addItem_(self.mi("Recargar panel", "reloadPanel:", "r", mods=CMD | SHIFT))

        m = sub("Ventana")
        m.addItem_(self.mi("Minimizar", "performMiniaturize:", "m", chain=True))
        m.addItem_(self.mi("Zoom", "performZoom:", chain=True))
        m.addItem_(sep())
        m.addItem_(self.mi("Traer todo al frente", "arrangeInFront:", target=A))
        A.setWindowsMenu_(m)

        m = sub("Ayuda")
        m.addItem_(self.mi("Ayuda de WebWatch", "openHelp:", "?"))
        m.addItem_(self.mi("Ver registro técnico", "openLog:"))
        A.setHelpMenu_(m)
        A.setMainMenu_(main)

    # ------------------------------------------------------------ acciones (selectores)
    def showWindow_(self, sender):
        self.show()

    def showWebs_(self, sender):
        self.show("webs")

    def showProducts_(self, sender):
        self.show("prod")

    def showHistory_(self, sender):
        self.show("hist")

    def openSettings_(self, sender):
        self.show("set")

    def checkUpdates_(self, sender):
        self.show("upd")

    def quitForUpdate_(self, obj):
        app().terminate_(None)

    def addWatch_(self, sender):
        self.show("add")

    def reloadPanel_(self, sender):
        if self.web is not None:
            self.web.reload_(None)

    def openURL_(self, sender):
        url = sender.representedObject()
        if url:
            NSWorkspace.sharedWorkspace().openURL_(NSURL.URLWithString_(url))

    def openCSV_(self, sender):
        p = ww.csv_path(ww.load_config())
        ww.open_path(p if p.exists() else ww.DATA)

    def openFolder_(self, sender):
        ww.open_path(ww.DATA)

    def openLog_(self, sender):
        ww.LOG_PATH.touch()
        ww.open_path(ww.LOG_PATH)

    def openHelp_(self, sender):
        p = ww.BASE / "LEEME.md"
        ww.open_path(p if p.exists() else ww.DATA)

    def togglePause_(self, sender):
        cfg = ww.load_config()
        cfg["paused"] = not cfg.get("paused")
        ww.save_config(cfg)
        self.refresh_(None)
        self.js("window.load&&load()")

    def runNow_(self, sender):
        if self.running or ww.read_progress().get("running"):
            self.show("webs")  # ya está revisando: enseña la tarjeta de progreso
            return
        self.running = True
        self.refresh_(None)

        def work():
            with objc.autorelease_pool():
                try:
                    ww.run_checks()
                except ww.Busy:
                    self.performSelectorOnMainThread_withObject_waitUntilDone_("showWindow:", None, False)
                except Exception as e:  # noqa: BLE001
                    print("Revisión:", e, flush=True)
                self.running = False
                self.performSelectorOnMainThread_withObject_waitUntilDone_("afterRun:", None, False)

        threading.Thread(target=work, daemon=True).start()

    def afterRun_(self, obj):
        self.refresh_(None)
        self.js("window.load&&load()")

    # ------------------------------------------------------------ menú de la barra y del Dock
    def refresh_(self, timer):
        sig = []
        for f in (ww.CONFIG_PATH, ww.STATE_PATH, ww.HISTORY_PATH, ww.UI_PATH, ww.PROGRESS_PATH, ww.UPDATE_PATH):
            try:
                sig.append(f.stat().st_mtime_ns)
            except OSError:
                sig.append(0)
        sig = (tuple(sig), self.running, int(time.time() // 300))
        if timer is not None and sig == self.sig:
            return  # nada ha cambiado: no relee ni reconstruye los menús
        self.sig = sig
        try:
            cfg = ww.load_config()
            state = ww.load_json(ww.STATE_PATH, {})
            hist = ww.load_json(ww.HISTORY_PATH, [])
            seen = ww.load_json(ww.UI_PATH, {}).get("seen", "")
        except Exception as e:  # noqa: BLE001
            print("refresh:", e, flush=True)
            return
        prog = ww.read_progress()
        busy = self.running or prog.get("running")
        alerts = [h for h in hist if h.get("status") == "ALERTA"]
        self.unseen = sum(1 for h in alerts if h.get("t", "") > seen)
        app().dockTile().setBadgeLabel_(str(self.unseen) if self.unseen else "")
        self.set_status_icon()
        times = [s["last"]["t"] for s in state.values() if s.get("last")]
        allw = ww.all_watches(cfg)
        n = sum(1 for w in allw if w.get("enabled", True))
        paused = cfg.get("paused")
        errors = [w["name"] for w in allw if state.get(w["id"], {}).get("errors")]

        M = self.status_menu
        M.removeAllItems()
        sep = NSMenuItem.separatorItem
        M.addItem_(self.mi(f"WebWatch · {n} webs vigiladas", enabled=False))
        if prog.get("running"):
            M.addItem_(self.mi(f"⏳ Revisando {prog.get('i', 0)} de {prog.get('n', 0)} · {short(prog.get('name'), 30)}",
                               "showWindow:"))
            if prog.get("step"):
                M.addItem_(self.mi(f"    {short(prog['step'], 50)}", enabled=False))
        else:
            M.addItem_(self.mi("⏳ Revisando…" if self.running else
                               f"Última revisión: {ago(max(times)) if times else 'nunca'}", enabled=False))
        if paused:
            M.addItem_(self.mi("⏸ Revisión automática en pausa", enabled=False))
        if errors:
            M.addItem_(self.mi(f"⚠️ Con problemas: {short(', '.join(errors), 40)}", "showWindow:"))
        upd = ww.update_status()
        if upd["available"]:
            M.addItem_(self.mi(f"⬆️ Actualizar a WebWatch {upd['latest']}…", "checkUpdates:"))
        M.addItem_(sep())
        M.addItem_(self.mi("Revisar ahora", "runNow:", "r", enabled=not busy))
        M.addItem_(self.mi("Abrir WebWatch", "showWindow:", "o"))
        M.addItem_(self.mi("Añadir web…", "addWatch:", "n"))
        M.addItem_(sep())
        M.addItem_(self.mi(f"Alertas recientes{f' · {self.unseen} sin ver' if self.unseen else ''}", enabled=False))
        recent = alerts[-6:][::-1]
        if not recent:
            M.addItem_(self.mi("    Ninguna todavía", enabled=False))
        for h in recent:
            dot = "● " if h["t"] > seen else "    "
            it = self.mi(f"{dot}{short(h['name'], 26)} — {short(h.get('detail') or h.get('note'), 42)}",
                         "openURL:", obj=h["url"])
            it.setToolTip_(f"{h['t']}\n{h.get('detail', '')}\nClic para abrir la web")
            M.addItem_(it)
        if alerts:
            M.addItem_(self.mi("    Ver todo el historial…", "showHistory:"))
        M.addItem_(sep())
        p = self.mi("Pausar revisión automática", "togglePause:")
        p.setState_(1 if paused else 0)
        M.addItem_(p)
        M.addItem_(self.mi("Abrir CSV de observaciones", "openCSV:"))
        M.addItem_(self.mi("Ajustes…", "openSettings:", ","))
        M.addItem_(sep())
        M.addItem_(self.mi("Salir de WebWatch", "terminate:", "q", target=app()))

        D = self.dock_menu
        D.removeAllItems()
        D.addItem_(self.mi("Revisando…" if busy else "Revisar ahora", "runNow:", enabled=not busy))
        D.addItem_(self.mi("Añadir web…", "addWatch:"))
        if self.unseen:
            D.addItem_(self.mi(f"Ver {self.unseen} alertas sin ver", "showHistory:"))
        p2 = self.mi("Pausar revisión automática", "togglePause:")
        p2.setState_(1 if paused else 0)
        D.addItem_(p2)


def main():
    ww.load_config()
    lock = open(ww.DATA / ".app.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        sys.exit(0)  # ya está abierta
    try:  # nombre en la barra de menús (si no, macOS pondría «Python»)
        info = NSBundle.mainBundle().localizedInfoDictionary() or NSBundle.mainBundle().infoDictionary()
        info["CFBundleName"] = "WebWatch"
    except Exception:  # noqa: BLE001
        pass
    A = app()
    A.setActivationPolicy_(NSApplicationActivationPolicyAccessory if "--background" in sys.argv
                           else NSApplicationActivationPolicyRegular)
    global DELEGATE
    DELEGATE = AppDelegate.alloc().init()
    A.setDelegate_(DELEGATE)
    AppHelper.runEventLoop()


if __name__ == "__main__":
    main()
