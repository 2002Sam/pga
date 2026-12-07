import AppKit
import WebKit

/// Modifier-only shortcuts arrive as flagsChanged events in an AppKit window.
final class ComposerShortcut {
    private var monitor: Any?
    private var armed = false
    var pinLayerEnabled = false

    init(web: WKWebView) {
        monitor = NSEvent.addLocalMonitorForEvents(matching: [.flagsChanged, .keyDown, .leftMouseDown, .rightMouseDown, .otherMouseDown]) { [weak self, weak web] event in
            guard let self, let web else { return event }
            guard let window = web.window, window.isKeyWindow else {
                self.armed = false
                return event
            }
            guard event.type == .keyDown || event.type == .flagsChanged else {
                self.armed = false
                return event
            }
            let flags = event.modifierFlags.intersection([.control, .shift, .command, .option, .function])
            // Ordinary typing never needs a stage page lookup.
            if event.type == .keyDown && flags != .control && flags != .command &&
                !(event.keyCode == 53 && flags.isEmpty) {
                self.armed = false
                return event
            }
            let browser = (web as? DropWebView)?.embeddedBrowser
            let responder = window.firstResponder
            // Handle the fixed-window shortcut in the native stage, including
            // when a PDF or embedded browser owns focus.
            // Karabiner can deliver a physical Ctrl shortcut as Command.
            let shortcutModifier = flags == .control || flags == .command
            let key = event.type == .keyDown ? event.charactersIgnoringModifiers?.lowercased() : nil
            if self.pinLayerEnabled, shortcutModifier, event.type == .keyDown,
               key == "p" || key == "h" || event.keyCode == 35 || event.keyCode == 4,
               event.window == nil || event.window === window,
               (responder as? NSTextInputClient)?.hasMarkedText() != true {
                self.armed = false
                if !event.isARepeat { web.evaluateJavaScript("window.stPinLayerToggle?.()", completionHandler: nil) }
                return nil
            }
            guard let responder = responder as? NSView else { self.armed = false; return event }
            let inHost = responder === web || responder.isDescendant(of: web)
            let isShortcut = event.type == .keyDown && event.window === window && shortcutModifier
            let page = browser?.stagePageForResponder(responder)
            if isShortcut, (responder as? NSTextInputClient)?.hasMarkedText() != true {
                // In the host, the DOM handler resolves the focused card or iframe.
                if key == "s", page != nil {
                    self.armed = false
                    if !event.isARepeat {
                        window.makeFirstResponder(web)
                        web.evaluateJavaScript("window.searchBox?.()", completionHandler: nil)
                    }
                    return nil
                }
                if key == "k", let page {
                    self.armed = false
                    if !event.isARepeat { browser?.emit(["id": page.id, "event": "pinPage"], from: page) }
                    return nil
                }
            }
            let escape = event.type == .keyDown && event.keyCode == 53 && flags.isEmpty && page != nil
            guard (event.type == .flagsChanged || escape),
                  page != nil || inHost else {
                self.armed = false
                return event
            }
            let modifierKey = [56, 59, 60, 62].contains(Int(event.keyCode))
            let toggle = self.armed && modifierKey && (flags == .control || flags == .shift)
            self.armed = modifierKey && flags == [.control, .shift]
            if (toggle || escape), let page {
                window.makeFirstResponder(web)
                browser?.emit(["id": page.id, "event": "leavePage"], from: page)
                if escape { return nil }
            } else if toggle {
                web.evaluateJavaScript("window.stToggleComposerFocus?.()", completionHandler: nil)
            }
            return event
        }
    }

    deinit { if let monitor { NSEvent.removeMonitor(monitor) } }
}
