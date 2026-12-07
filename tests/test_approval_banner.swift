import AppKit

@main struct ApprovalBannerTests {
    static func main() {
        let app = NSApplication.shared
        app.setActivationPolicy(.accessory)
        let banner = ApprovalBanner()
        func row(_ id: String, _ owner: String) -> [String: Any] {
            let tag = owner + ":chat:worker"
            return ["id": id, "started": 1, "agent": "codex", "tags": ["conversation": tag, "task_title": "测试读取源码"],
                    "approval": ["id": id, "conversation": tag, "details": ["command":"pwd","cwd":"/fixture/project"]]]
        }
        let rows = LiveRun.parse([row("a", "owner"), row("b", "owner"), row("c", "someone")], uid: "owner")
        precondition(rows.count == 2)
        var decisions: [String] = []
        var reply: ((String?) -> Void)?
        func render(_ rows: [LiveRun]) {
            banner.sync(rows, owner: "owner") { id, decision, done in
                decisions.append(id + ":" + decision)
                reply = done
            }
        }
        func card() -> NSWindow? { app.windows.first { $0.title == "PGA 权限审核" && $0.isVisible } }
        func button(_ decision: String) -> NSButton {
            let stack = card()!.contentView!.subviews.compactMap { $0 as? NSStackView }.first!
            return stack.arrangedSubviews.compactMap { $0 as? NSButton }.first { $0.identifier?.rawValue == decision }!
        }
        let focused = app.keyWindow
        render(rows)
        let win = card()!, screen = win.screen!.visibleFrame
        precondition(abs(screen.maxX - win.frame.maxX - 12) < 1 && abs(screen.maxY - win.frame.maxY - 12) < 1)
        precondition(app.keyWindow === focused)
        let link = win.contentView!.subviews.compactMap { $0 as? NSButton }.first!
        precondition(link.title.contains("测试读取源码"))
        var opened: String?
        banner.openConversation = { opened = $0.key }
        link.performClick(nil)
        precondition(opened == rows[0].key && decisions.isEmpty && card() != nil)
        precondition(!win.contentView!.subviews.contains { $0 is NSScrollView })
        button("allow").performClick(nil); precondition(!button("allow").isEnabled)
        render(rows); precondition(!button("deny").isEnabled)
        reply?("测试网络中断"); precondition(button("allow").isEnabled)
        button("deny").performClick(nil); reply?(nil)
        render(rows) // The previous snapshot may still contain the answered request.
        button("allow").performClick(nil); reply?(nil)
        precondition(decisions == ["a:allow", "a:deny", "b:allow"] && card() == nil)
        render([])
        render([rows[0]])
        precondition(card() != nil)
        render([]); precondition(card() == nil)
        print("Native approval panel: top-right placement, focus, scoped queue, direct decisions, retry and expiry passed")
    }
}
