import AppKit

/// One nonactivating card, next to the menu bar. Pending requests stay in server order.
final class ApprovalBanner: NSObject {
    typealias Answer = (String, String, @escaping (String?) -> Void) -> Void
    var openConversation: ((LiveRun) -> Void)?
    private var panel: NSPanel?
    private var queue: [LiveRun] = []
    private var settled = Set<String>()
    private var current: String?
    private var owner = ""
    private var respond: Answer?
    private var buttons: [NSButton] = []

    func sync(_ runs: [LiveRun], owner: String, answer: @escaping Answer) {
        if self.owner != owner {
            self.owner = owner
            current = nil
            settled.removeAll()
        }
        let waiting = runs.filter { $0.running && $0.approval != nil }
        settled.formIntersection(waiting.compactMap { $0.approval?.id })
        queue = waiting.filter { !settled.contains($0.approval!.id) }
        respond = answer
        display()
    }

    private func display() {
        guard let run = queue.first, let approval = run.approval else {
            panel?.orderOut(nil); panel = nil; current = nil; buttons.removeAll()
            return
        }
        if current == approval.id { return }
        guard let screen = NSApp.keyWindow?.screen ?? NSScreen.main ?? NSScreen.screens.first else { return }
        current = approval.id
        buttons = [("拒绝","deny"), ("本对话完全批准","full"), ("允许这次","allow")].map { label, decision in
            let button = NSButton(title: label, target: self, action: #selector(decide(_:)))
            button.bezelStyle = .rounded
            button.identifier = NSUserInterfaceItemIdentifier(decision)
            return button
        }
        let actions = NSStackView(views: buttons)
        actions.spacing = 6
        let bounds = screen.visibleFrame
        let margin: CGFloat = 12
        if actions.fittingSize.width + 4 * margin > bounds.width {
            actions.orientation = .vertical
        }
        let title = run.taskTitle.isEmpty ? run.key : run.taskTitle
        let link = NSButton(title: title + " ↗", target: self, action: #selector(openRequest))
        link.isBordered = false; link.alignment = .left; link.contentTintColor = .linkColor
        link.lineBreakMode = .byTruncatingTail; link.toolTip = "查看对话 · " + title
        let size = NSSize(width: actions.fittingSize.width, height: actions.fittingSize.height + link.fittingSize.height + 6)
        let frame = NSRect(x: bounds.maxX - size.width - 3 * margin,
                           y: bounds.maxY - size.height - 3 * margin,
                           width: size.width + 2 * margin, height: size.height + 2 * margin)
        let window = panel ?? NSPanel(contentRect: frame, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        panel = window
        window.title = "PGA 权限审核"
        window.isReleasedWhenClosed = false; window.hidesOnDeactivate = false
        window.level = .statusBar; window.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .ignoresCycle]
        window.hasShadow = true; window.isOpaque = false; window.backgroundColor = .clear
        window.setFrame(frame, display: false)
        let root = NSVisualEffectView(frame: NSRect(origin: .zero, size: frame.size))
        root.material = .popover; root.state = .active; root.wantsLayer = true
        root.layer?.cornerRadius = 14; root.layer?.masksToBounds = true
        root.layer?.borderWidth = 1; root.layer?.borderColor = NSColor.separatorColor.cgColor
        window.contentView = root
        root.addSubview(link)
        link.translatesAutoresizingMaskIntoConstraints = false
        root.addSubview(actions)
        actions.translatesAutoresizingMaskIntoConstraints = false
        NSLayoutConstraint.activate([
            actions.centerXAnchor.constraint(equalTo: root.centerXAnchor),
            actions.bottomAnchor.constraint(equalTo: root.bottomAnchor, constant: -margin),
            link.leadingAnchor.constraint(equalTo: root.leadingAnchor, constant: margin),
            link.trailingAnchor.constraint(equalTo: root.trailingAnchor, constant: -margin),
            link.topAnchor.constraint(equalTo: root.topAnchor, constant: margin)
        ])
        window.orderFrontRegardless()
        NSAccessibility.post(element: root, notification: .announcementRequested, userInfo: [.announcement: "PGA 需要你的授权", .priority: NSAccessibilityPriorityLevel.high.rawValue])
    }

    @objc private func openRequest() {
        if let run = queue.first { openConversation?(run) }
    }

    @objc private func decide(_ button: NSButton) {
        guard button.isEnabled, let id = current, let choice = button.identifier?.rawValue, let respond else { return }
        let account = owner
        buttons.forEach { $0.isEnabled = false }
        respond(id, choice) { [weak self] error in
            guard let self, self.owner == account, self.current == id else { return }
            if let error {
                button.toolTip = error
                NSSound.beep()
                NSAccessibility.post(element: button, notification: .announcementRequested, userInfo: [.announcement: error, .priority: NSAccessibilityPriorityLevel.high.rawValue])
                self.buttons.forEach { $0.isEnabled = true }
            } else {
                self.settled.insert(id)
                self.queue.removeAll { $0.approval?.id == id }
                self.display()
            }
        }
    }
}
