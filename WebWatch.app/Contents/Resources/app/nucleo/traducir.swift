// traducir: traduce textos con el traductor de macOS, sin conexión (idiomas descargados en Ajustes).
// Uso: traducir <origen> <destino> "texto"   (p. ej. es de "aspirador portátil")
// Salida JSON: {"ok":true,"text":"…"} o {"ok":false,"error":"…","status":"…"}
import Foundation
import Translation

func out(_ d: [String: Any]) {
    let data = try! JSONSerialization.data(withJSONObject: d)
    print(String(data: data, encoding: .utf8)!)
}

@main
struct Traducir {
    static func main() async {
        let a = CommandLine.arguments
        guard a.count >= 4 else { out(["ok": false, "error": "uso: traducir es de texto"]); exit(2) }
        let src = Locale.Language(identifier: a[1]), dst = Locale.Language(identifier: a[2])
        let text = a[3...].joined(separator: " ")
        let st = await LanguageAvailability().status(from: src, to: dst)
        switch st {
        case .installed:
            do {
                let s = TranslationSession(installedSource: src, target: dst)
                let r = try await s.translate(text)
                out(["ok": true, "text": r.targetText])
            } catch {
                out(["ok": false, "error": "\(error)", "status": "installed"])
            }
        case .supported:
            out(["ok": false, "error": "idioma sin descargar", "status": "supported"])
        default:
            out(["ok": false, "error": "par de idiomas no disponible", "status": "unsupported"])
        }
    }
}
