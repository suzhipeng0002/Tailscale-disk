import Cocoa
import WebKit

struct DiskSnapshot {
    let name: String
    let mount: String
    let status: String
    let usedBytes: Double
    let freeBytes: Double
    let totalBytes: Double
    let browsePath: String?
}

struct DeviceSnapshot {
    let name: String
    let os: String
    let online: Bool
    let connectionLabel: String
    let disks: [DiskSnapshot]
}

struct OverviewSnapshot {
    let connected: Bool
    let onlineDevices: Int
    let totalDevices: Int
    let totalBytes: Double
    let usedBytes: Double
    let freeBytes: Double
    let usedPercent: Double
    let tailscaleURL: String?
    let devices: [DeviceSnapshot]
}

private func formatStorage(_ bytes: Double) -> String {
    let units = ["B", "KB", "MB", "GB", "TB", "PB"]
    var val = bytes
    var idx = 0
    while val >= 1024 && idx < units.count - 1 {
        val /= 1024
        idx += 1
    }
    return String(format: idx == 0 ? "%.0f %@" : "%.1f %@", val, units[idx])
}

// MARK: - Custom Progress Bar View
final class GradientBarView: NSView {
    var progress: CGFloat = 0 { didSet { needsDisplay = true } }
    var isHigh: Bool = false { didSet { needsDisplay = true } }

    override func draw(_ dirtyRect: NSRect) {
        let radius = bounds.height / 2
        NSColor(calibratedWhite: 1.0, alpha: 0.1).setFill()
        NSBezierPath(roundedRect: bounds, xRadius: radius, yRadius: radius).fill()

        let w = max(bounds.height, bounds.width * min(max(progress, 0), 1))
        guard progress > 0 else { return }
        let fillRect = NSRect(x: 0, y: 0, width: w, height: bounds.height)
        let path = NSBezierPath(roundedRect: fillRect, xRadius: radius, yRadius: radius)
        let colors = isHigh
            ? [NSColor(calibratedRed: 0.96, green: 0.62, blue: 0.04, alpha: 1), NSColor(calibratedRed: 0.94, green: 0.27, blue: 0.27, alpha: 1)]
            : [NSColor(calibratedRed: 0.23, green: 0.51, blue: 0.96, alpha: 1), NSColor(calibratedRed: 0.13, green: 0.80, blue: 0.55, alpha: 1)]
        if let grad = NSGradient(colors: colors) {
            grad.draw(in: path, angle: 0)
        }
    }
}

// MARK: - Hoverable Card Button
final class DiskRowView: NSView {
    private let browsePath: String?
    private let onClick: (String) -> Void
    private var tracking: NSTrackingArea?
    private var isHover = false { didSet { needsDisplay = true } }

    init(disk: DiskSnapshot, onClick: @escaping (String) -> Void) {
        self.browsePath = disk.browsePath
        self.onClick = onClick
        super.init(frame: .zero)
        wantsLayer = true
        layer?.cornerRadius = 9
        translatesAutoresizingMaskIntoConstraints = false

        let icon = NSImageView()
        icon.image = NSImage(systemSymbolName: disk.mount == "/" ? "internaldrive.fill" : "externaldrive.fill", accessibilityDescription: nil)
        icon.contentTintColor = disk.status == "ok" ? NSColor(calibratedRed: 0.38, green: 0.65, blue: 0.98, alpha: 1) : .secondaryLabelColor
        icon.translatesAutoresizingMaskIntoConstraints = false

        let nameLbl = NSTextField(labelWithString: disk.name)
        nameLbl.font = .systemFont(ofSize: 12.5, weight: .semibold)
        nameLbl.textColor = .white
        nameLbl.lineBreakMode = .byTruncatingTail

        let ok = disk.status == "ok" && disk.totalBytes > 0
        let pct = ok ? (disk.usedBytes / disk.totalBytes) : 0
        let rightText = ok ? "可用 \(formatStorage(disk.freeBytes))" : "离线/不可读"
        let rightLbl = NSTextField(labelWithString: rightText)
        rightLbl.font = .monospacedDigitSystemFont(ofSize: 11.5, weight: .medium)
        rightLbl.textColor = ok ? NSColor(calibratedRed: 0.53, green: 0.94, blue: 0.67, alpha: 1) : NSColor(calibratedRed: 0.99, green: 0.65, blue: 0.65, alpha: 1)
        rightLbl.alignment = .right

        let subText = ok ? "\(formatStorage(disk.usedBytes)) / \(formatStorage(disk.totalBytes)) (\(String(format: "%.0f%%", pct * 100)))" : disk.mount
        let subLbl = NSTextField(labelWithString: subText)
        subLbl.font = .monospacedDigitSystemFont(ofSize: 10.5, weight: .regular)
        subLbl.textColor = NSColor(calibratedWhite: 0.65, alpha: 1)

        let bar = GradientBarView()
        bar.progress = CGFloat(pct)
        bar.isHigh = pct >= 0.85
        bar.translatesAutoresizingMaskIntoConstraints = false

        let topRow = NSStackView(views: [nameLbl, rightLbl])
        topRow.orientation = .horizontal
        topRow.distribution = .fill
        nameLbl.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        rightLbl.setContentHuggingPriority(.required, for: .horizontal)

        let rightCol = NSStackView(views: [topRow, bar, subLbl])
        rightCol.orientation = .vertical
        rightCol.alignment = .leading
        rightCol.spacing = 4
        rightCol.translatesAutoresizingMaskIntoConstraints = false

        addSubview(icon)
        addSubview(rightCol)

        NSLayoutConstraint.activate([
            heightAnchor.constraint(equalToConstant: 52),
            icon.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 10),
            icon.centerYAnchor.constraint(equalTo: centerYAnchor),
            icon.widthAnchor.constraint(equalToConstant: 20),
            icon.heightAnchor.constraint(equalToConstant: 20),

            rightCol.leadingAnchor.constraint(equalTo: icon.trailingAnchor, constant: 10),
            rightCol.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -10),
            rightCol.centerYAnchor.constraint(equalTo: centerYAnchor),

            topRow.widthAnchor.constraint(equalTo: rightCol.widthAnchor),
            bar.widthAnchor.constraint(equalTo: rightCol.widthAnchor),
            bar.heightAnchor.constraint(equalToConstant: 5),
        ])
    }

    required init?(coder: NSCoder) { fatalError() }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        if let t = tracking { removeTrackingArea(t) }
        tracking = NSTrackingArea(rect: bounds, options: [.mouseEnteredAndExited, .activeAlways], owner: self, userInfo: nil)
        addTrackingArea(tracking!)
    }

    override func mouseEntered(with event: NSEvent) {
        if browsePath != nil { isHover = true }
    }

    override func mouseExited(with event: NSEvent) {
        isHover = false
    }

    override func mouseUp(with event: NSEvent) {
        if let path = browsePath { onClick(path) }
    }

    override func draw(_ dirtyRect: NSRect) {
        let bg = isHover
            ? NSColor(calibratedRed: 0.23, green: 0.51, blue: 0.96, alpha: 0.22)
            : NSColor(calibratedWhite: 1.0, alpha: 0.05)
        bg.setFill()
        NSBezierPath(roundedRect: bounds, xRadius: 9, yRadius: 9).fill()
    }
}

// MARK: - Centered Hoverable Action Button
final class PopoverActionButton: NSView {
    private let baseBg: NSColor
    private let hoverBg: NSColor
    private let onClick: () -> Void
    private var tracking: NSTrackingArea?
    private var isHover = false { didSet { needsDisplay = true } }

    init(title: String, symbol: String, primary: Bool, danger: Bool = false, onClick: @escaping () -> Void) {
        self.onClick = onClick
        if primary {
            self.baseBg = NSColor(calibratedRed: 0.23, green: 0.51, blue: 0.96, alpha: 1)
            self.hoverBg = NSColor(calibratedRed: 0.30, green: 0.58, blue: 0.99, alpha: 1)
        } else if danger {
            self.baseBg = NSColor(calibratedRed: 0.94, green: 0.27, blue: 0.27, alpha: 0.16)
            self.hoverBg = NSColor(calibratedRed: 0.94, green: 0.27, blue: 0.27, alpha: 0.28)
        } else {
            self.baseBg = NSColor(calibratedWhite: 1.0, alpha: 0.08)
            self.hoverBg = NSColor(calibratedWhite: 1.0, alpha: 0.15)
        }
        super.init(frame: .zero)
        wantsLayer = true
        layer?.cornerRadius = 8
        translatesAutoresizingMaskIntoConstraints = false

        let tint: NSColor = danger ? NSColor(calibratedRed: 0.99, green: 0.65, blue: 0.65, alpha: 1) : .white
        let icon = NSImageView()
        let cfg = NSImage.SymbolConfiguration(pointSize: 12.5, weight: .semibold)
        icon.image = NSImage(systemSymbolName: symbol, accessibilityDescription: title)?.withSymbolConfiguration(cfg)
        icon.contentTintColor = tint
        icon.translatesAutoresizingMaskIntoConstraints = false

        let lbl = NSTextField(labelWithString: title)
        lbl.font = .systemFont(ofSize: 12, weight: .semibold)
        lbl.textColor = tint

        let stack = NSStackView(views: [icon, lbl])
        stack.orientation = .horizontal
        stack.alignment = .centerY
        stack.spacing = 6
        stack.translatesAutoresizingMaskIntoConstraints = false
        addSubview(stack)

        NSLayoutConstraint.activate([
            heightAnchor.constraint(equalToConstant: 34),
            stack.centerXAnchor.constraint(equalTo: centerXAnchor),
            stack.centerYAnchor.constraint(equalTo: centerYAnchor),
        ])
    }

    required init?(coder: NSCoder) { fatalError() }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        if let t = tracking { removeTrackingArea(t) }
        tracking = NSTrackingArea(rect: bounds, options: [.mouseEnteredAndExited, .activeAlways], owner: self, userInfo: nil)
        addTrackingArea(tracking!)
    }

    override func mouseEntered(with event: NSEvent) { isHover = true }
    override func mouseExited(with event: NSEvent) { isHover = false }
    override func mouseUp(with event: NSEvent) { onClick() }

    override func draw(_ dirtyRect: NSRect) {
        (isHover ? hoverBg : baseBg).setFill()
        NSBezierPath(roundedRect: bounds, xRadius: 8, yRadius: 8).fill()
    }
}

// MARK: - Rich Popover Controller
final class StatusPopoverViewController: NSViewController {
    var onOpenWindow: (() -> Void)?
    var onRefresh: (() -> Void)?
    var onOpenBrowser: (() -> Void)?
    var onRestart: (() -> Void)?
    var onQuit: (() -> Void)?
    var onOpenDisk: ((String) -> Void)?

    private let statusDot = NSView()
    private let statusBadgeLbl = NSTextField(labelWithString: "加载中…")
    private let domainLbl = NSTextField(labelWithString: "私有网络存储")
    private let freeBigLbl = NSTextField(labelWithString: "-")
    private let totalSubLbl = NSTextField(labelWithString: "正在读取存储信息…")
    private let totalBar = GradientBarView()
    private let disksStack = NSStackView()

    override func loadView() {
        let container = NSVisualEffectView(frame: NSRect(x: 0, y: 0, width: 332, height: 390))
        container.material = .popover
        container.blendingMode = .behindWindow
        container.state = .active
        container.appearance = NSAppearance(named: .darkAqua)
        self.view = container

        let root = NSStackView()
        root.orientation = .vertical
        root.alignment = .leading
        root.spacing = 12
        root.translatesAutoresizingMaskIntoConstraints = false
        container.addSubview(root)

        // 1. Header
        let appIcon = NSImageView()
        appIcon.image = NSApp.applicationIconImage
        appIcon.translatesAutoresizingMaskIntoConstraints = false
        NSLayoutConstraint.activate([
            appIcon.widthAnchor.constraint(equalToConstant: 32),
            appIcon.heightAnchor.constraint(equalToConstant: 32),
        ])

        let titleLbl = NSTextField(labelWithString: "Tailscale Disk")
        titleLbl.font = .systemFont(ofSize: 14, weight: .bold)
        titleLbl.textColor = .white

        domainLbl.font = .systemFont(ofSize: 11, weight: .regular)
        domainLbl.textColor = NSColor(calibratedWhite: 0.65, alpha: 1)
        domainLbl.lineBreakMode = .byTruncatingMiddle

        let titleCol = NSStackView(views: [titleLbl, domainLbl])
        titleCol.orientation = .vertical
        titleCol.alignment = .leading
        titleCol.spacing = 1

        statusDot.wantsLayer = true
        statusDot.layer?.cornerRadius = 4
        statusDot.layer?.backgroundColor = NSColor.systemGreen.cgColor
        statusDot.translatesAutoresizingMaskIntoConstraints = false
        NSLayoutConstraint.activate([
            statusDot.widthAnchor.constraint(equalToConstant: 8),
            statusDot.heightAnchor.constraint(equalToConstant: 8),
        ])

        statusBadgeLbl.font = .systemFont(ofSize: 11, weight: .semibold)
        statusBadgeLbl.textColor = NSColor(calibratedRed: 0.53, green: 0.94, blue: 0.67, alpha: 1)

        let badgeStack = NSStackView(views: [statusDot, statusBadgeLbl])
        badgeStack.orientation = .horizontal
        badgeStack.spacing = 5
        badgeStack.edgeInsets = NSEdgeInsets(top: 3, left: 8, bottom: 3, right: 8)
        badgeStack.wantsLayer = true
        badgeStack.layer?.cornerRadius = 10
        badgeStack.layer?.backgroundColor = NSColor(calibratedRed: 0.13, green: 0.77, blue: 0.37, alpha: 0.18).cgColor

        let headerRow = NSStackView(views: [appIcon, titleCol, NSView(), badgeStack])
        headerRow.orientation = .horizontal
        headerRow.alignment = .centerY
        headerRow.spacing = 9
        headerRow.translatesAutoresizingMaskIntoConstraints = false

        // 2. Summary Card
        let summaryCard = NSView()
        summaryCard.wantsLayer = true
        summaryCard.layer?.cornerRadius = 11
        summaryCard.layer?.backgroundColor = NSColor(calibratedWhite: 1.0, alpha: 0.06).cgColor
        summaryCard.layer?.borderWidth = 1
        summaryCard.layer?.borderColor = NSColor(calibratedWhite: 1.0, alpha: 0.09).cgColor
        summaryCard.translatesAutoresizingMaskIntoConstraints = false

        let freeTitle = NSTextField(labelWithString: "可用存储空间")
        freeTitle.font = .systemFont(ofSize: 11, weight: .medium)
        freeTitle.textColor = NSColor(calibratedWhite: 0.68, alpha: 1)

        freeBigLbl.font = .monospacedDigitSystemFont(ofSize: 22, weight: .bold)
        freeBigLbl.textColor = .white

        totalSubLbl.font = .monospacedDigitSystemFont(ofSize: 11, weight: .regular)
        totalSubLbl.textColor = NSColor(calibratedWhite: 0.7, alpha: 1)

        totalBar.translatesAutoresizingMaskIntoConstraints = false
        let sumStack = NSStackView(views: [freeTitle, freeBigLbl, totalBar, totalSubLbl])
        sumStack.orientation = .vertical
        sumStack.alignment = .leading
        sumStack.spacing = 5
        sumStack.translatesAutoresizingMaskIntoConstraints = false
        summaryCard.addSubview(sumStack)

        NSLayoutConstraint.activate([
            sumStack.topAnchor.constraint(equalTo: summaryCard.topAnchor, constant: 11),
            sumStack.bottomAnchor.constraint(equalTo: summaryCard.bottomAnchor, constant: -11),
            sumStack.leadingAnchor.constraint(equalTo: summaryCard.leadingAnchor, constant: 12),
            sumStack.trailingAnchor.constraint(equalTo: summaryCard.trailingAnchor, constant: -12),
            totalBar.widthAnchor.constraint(equalTo: sumStack.widthAnchor),
            totalBar.heightAnchor.constraint(equalToConstant: 6),
        ])

        // 3. Disks Section (grouped by device)
        let disksTitle = NSTextField(labelWithString: "设备与磁盘（点击本机磁盘在 Finder 打开）")
        disksTitle.font = .systemFont(ofSize: 11, weight: .semibold)
        disksTitle.textColor = NSColor(calibratedWhite: 0.6, alpha: 1)

        disksStack.orientation = .vertical
        disksStack.alignment = .leading
        disksStack.spacing = 8
        disksStack.translatesAutoresizingMaskIntoConstraints = false

        // 4. Action Buttons Grid (2x2) + Quit
        let openBtn = PopoverActionButton(title: "打开主窗口", symbol: "macwindow", primary: true) { [weak self] in self?.onOpenWindow?() }
        let browserBtn = PopoverActionButton(title: "浏览器打开", symbol: "safari", primary: false) { [weak self] in self?.onOpenBrowser?() }
        let refreshBtn = PopoverActionButton(title: "刷新状态", symbol: "arrow.clockwise", primary: false) { [weak self] in self?.onRefresh?() }
        let restartBtn = PopoverActionButton(title: "重启服务", symbol: "bolt.horizontal.circle", primary: false) { [weak self] in self?.onRestart?() }

        let row1 = NSStackView(views: [openBtn, browserBtn])
        row1.orientation = .horizontal
        row1.distribution = .fillEqually
        row1.spacing = 8

        let row2 = NSStackView(views: [refreshBtn, restartBtn])
        row2.orientation = .horizontal
        row2.distribution = .fillEqually
        row2.spacing = 8

        let quitBtn = PopoverActionButton(title: "退出并停止网盘服务", symbol: "power", primary: false, danger: true) { [weak self] in self?.onQuit?() }

        root.addArrangedSubview(headerRow)
        root.addArrangedSubview(summaryCard)
        root.addArrangedSubview(disksTitle)
        root.addArrangedSubview(disksStack)
        root.addArrangedSubview(row1)
        root.addArrangedSubview(row2)
        root.addArrangedSubview(quitBtn)

        NSLayoutConstraint.activate([
            root.topAnchor.constraint(equalTo: container.topAnchor, constant: 14),
            root.bottomAnchor.constraint(equalTo: container.bottomAnchor, constant: -14),
            root.leadingAnchor.constraint(equalTo: container.leadingAnchor, constant: 14),
            root.trailingAnchor.constraint(equalTo: container.trailingAnchor, constant: -14),
            headerRow.widthAnchor.constraint(equalTo: root.widthAnchor),
            summaryCard.widthAnchor.constraint(equalTo: root.widthAnchor),
            disksStack.widthAnchor.constraint(equalTo: root.widthAnchor),
            row1.widthAnchor.constraint(equalTo: root.widthAnchor),
            row2.widthAnchor.constraint(equalTo: root.widthAnchor),
            quitBtn.widthAnchor.constraint(equalTo: root.widthAnchor),
        ])
    }

    func update(with snap: OverviewSnapshot) {
        if !snap.connected {
            statusDot.layer?.backgroundColor = NSColor.systemRed.cgColor
            statusBadgeLbl.stringValue = "未连接"
            statusBadgeLbl.textColor = NSColor(calibratedRed: 0.99, green: 0.65, blue: 0.65, alpha: 1)
            freeBigLbl.stringValue = "-"
            totalSubLbl.stringValue = "后台服务未响应，请点击重启服务"
            totalBar.progress = 0
            disksStack.arrangedSubviews.forEach { $0.removeFromSuperview() }
            return
        }

        statusDot.layer?.backgroundColor = NSColor.systemGreen.cgColor
        statusBadgeLbl.stringValue = "在线 \(snap.onlineDevices)/\(snap.totalDevices)"
        statusBadgeLbl.textColor = NSColor(calibratedRed: 0.53, green: 0.94, blue: 0.67, alpha: 1)
        if let ts = snap.tailscaleURL {
            domainLbl.stringValue = ts.replacingOccurrences(of: "https://", with: "")
        }

        freeBigLbl.stringValue = formatStorage(snap.freeBytes)
        totalSubLbl.stringValue = "已用 \(formatStorage(snap.usedBytes)) / \(formatStorage(snap.totalBytes)) · 使用率 \(String(format: "%.1f%%", snap.usedPercent))"
        totalBar.progress = CGFloat(snap.usedPercent / 100.0)
        totalBar.isHigh = snap.usedPercent >= 85.0

        disksStack.arrangedSubviews.forEach { $0.removeFromSuperview() }
        var totalDiskRows = 0
        for dev in snap.devices {
            // Device group header row
            let dot = NSView()
            dot.wantsLayer = true
            dot.layer?.cornerRadius = 3.5
            dot.layer?.backgroundColor = (dev.online ? NSColor.systemGreen : NSColor.systemGray).cgColor
            dot.translatesAutoresizingMaskIntoConstraints = false
            NSLayoutConstraint.activate([
                dot.widthAnchor.constraint(equalToConstant: 7),
                dot.heightAnchor.constraint(equalToConstant: 7),
            ])

            let devIcon = NSImageView()
            let symName = dev.os.lowercased().contains("mac") ? "laptopcomputer" : "server.rack"
            devIcon.image = NSImage(systemSymbolName: symName, accessibilityDescription: nil)
            devIcon.contentTintColor = NSColor(calibratedWhite: 0.78, alpha: 1)
            devIcon.translatesAutoresizingMaskIntoConstraints = false
            NSLayoutConstraint.activate([
                devIcon.widthAnchor.constraint(equalToConstant: 14),
                devIcon.heightAnchor.constraint(equalToConstant: 14),
            ])

            let devName = NSTextField(labelWithString: dev.name)
            devName.font = .systemFont(ofSize: 11.5, weight: .semibold)
            devName.textColor = NSColor(calibratedWhite: 0.9, alpha: 1)
            devName.lineBreakMode = .byTruncatingTail

            let connLbl = NSTextField(labelWithString: dev.connectionLabel)
            connLbl.font = .systemFont(ofSize: 10.5, weight: .medium)
            connLbl.textColor = dev.online ? NSColor(calibratedRed: 0.58, green: 0.77, blue: 0.99, alpha: 1) : NSColor(calibratedWhite: 0.55, alpha: 1)
            connLbl.setContentHuggingPriority(.required, for: .horizontal)

            let devHeader = NSStackView(views: [dot, devIcon, devName, NSView(), connLbl])
            devHeader.orientation = .horizontal
            devHeader.alignment = .centerY
            devHeader.spacing = 6
            devHeader.translatesAutoresizingMaskIntoConstraints = false

            let groupStack = NSStackView()
            groupStack.orientation = .vertical
            groupStack.alignment = .leading
            groupStack.spacing = 6
            groupStack.translatesAutoresizingMaskIntoConstraints = false
            groupStack.addArrangedSubview(devHeader)
            devHeader.widthAnchor.constraint(equalTo: groupStack.widthAnchor).isActive = true

            for dk in dev.disks {
                totalDiskRows += 1
                let row = DiskRowView(disk: dk) { [weak self] path in
                    self?.onOpenDisk?(path)
                }
                groupStack.addArrangedSubview(row)
                row.widthAnchor.constraint(equalTo: groupStack.widthAnchor).isActive = true
            }

            disksStack.addArrangedSubview(groupStack)
            groupStack.widthAnchor.constraint(equalTo: disksStack.widthAnchor).isActive = true
        }

        // Resize popover height cleanly to fit grouped devices and disks
        let height = min(680, CGFloat(275 + snap.devices.count * 26 + max(1, totalDiskRows) * 58))
        preferredContentSize = NSSize(width: 332, height: height)
    }
}

// MARK: - Single-Window Multi-Client Tab Pill
struct EntryTabItem {
    let key: String
    var title: String
    let url: URL
    let closable: Bool
    let webView: WKWebView
}

final class EntryTabPillView: NSView {
    private let isActive: Bool
    private let onSelect: () -> Void
    private let onClose: (() -> Void)?
    private var tracking: NSTrackingArea?
    private var isHover = false { didSet { needsDisplay = true } }

    init(title: String, active: Bool, closable: Bool, onSelect: @escaping () -> Void, onClose: (() -> Void)?) {
        self.isActive = active
        self.onSelect = onSelect
        self.onClose = onClose
        super.init(frame: .zero)
        wantsLayer = true
        layer?.cornerRadius = 7
        translatesAutoresizingMaskIntoConstraints = false

        let dot = NSView()
        dot.wantsLayer = true
        dot.layer?.cornerRadius = 3
        dot.layer?.backgroundColor = (active
            ? NSColor(calibratedRed: 0.20, green: 0.85, blue: 0.50, alpha: 1)
            : NSColor(calibratedWhite: 0.55, alpha: 0.7)).cgColor
        dot.translatesAutoresizingMaskIntoConstraints = false
        NSLayoutConstraint.activate([
            dot.widthAnchor.constraint(equalToConstant: 6),
            dot.heightAnchor.constraint(equalToConstant: 6),
        ])

        let lbl = NSTextField(labelWithString: title)
        lbl.font = .systemFont(ofSize: 12, weight: active ? .semibold : .medium)
        lbl.textColor = active ? .white : NSColor(calibratedWhite: 0.76, alpha: 1)
        lbl.lineBreakMode = .byTruncatingTail
        lbl.maximumNumberOfLines = 1

        var views: [NSView] = [dot, lbl]
        if closable {
            let closeBtn = NSButton(title: "×", target: self, action: #selector(handleClose))
            closeBtn.isBordered = false
            closeBtn.font = .systemFont(ofSize: 13, weight: .medium)
            closeBtn.contentTintColor = NSColor(calibratedWhite: 0.68, alpha: 1)
            closeBtn.translatesAutoresizingMaskIntoConstraints = false
            NSLayoutConstraint.activate([
                closeBtn.widthAnchor.constraint(equalToConstant: 16),
                closeBtn.heightAnchor.constraint(equalToConstant: 16),
            ])
            views.append(closeBtn)
        }

        let stack = NSStackView(views: views)
        stack.orientation = .horizontal
        stack.alignment = .centerY
        stack.spacing = 6
        stack.translatesAutoresizingMaskIntoConstraints = false
        addSubview(stack)

        NSLayoutConstraint.activate([
            heightAnchor.constraint(equalToConstant: 26),
            widthAnchor.constraint(lessThanOrEqualToConstant: 220),
            stack.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 10),
            stack.trailingAnchor.constraint(equalTo: trailingAnchor, constant: closable ? -6 : -10),
            stack.centerYAnchor.constraint(equalTo: centerYAnchor),
        ])
    }

    required init?(coder: NSCoder) { fatalError() }

    @objc private func handleClose() { onClose?() }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        if let t = tracking { removeTrackingArea(t) }
        tracking = NSTrackingArea(rect: bounds, options: [.mouseEnteredAndExited, .activeAlways], owner: self, userInfo: nil)
        addTrackingArea(tracking!)
    }

    override func mouseEntered(with event: NSEvent) { isHover = true }
    override func mouseExited(with event: NSEvent) { isHover = false }
    override func mouseUp(with event: NSEvent) { onSelect() }

    override func draw(_ dirtyRect: NSRect) {
        let bg: NSColor
        if isActive {
            bg = NSColor(calibratedRed: 0.23, green: 0.51, blue: 0.96, alpha: 0.28)
        } else if isHover {
            bg = NSColor(calibratedWhite: 1.0, alpha: 0.10)
        } else {
            bg = NSColor(calibratedWhite: 1.0, alpha: 0.04)
        }
        bg.setFill()
        let path = NSBezierPath(roundedRect: bounds, xRadius: 7, yRadius: 7)
        path.fill()
        if isActive {
            NSColor(calibratedRed: 0.38, green: 0.65, blue: 0.98, alpha: 0.55).setStroke()
            path.lineWidth = 1
            path.stroke()
        }
    }
}

// MARK: - Main AppDelegate
final class AppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate, WKUIDelegate, WKNavigationDelegate, WKDownloadDelegate, WKScriptMessageHandler {
    private var window: NSWindow!
    private var webView: WKWebView!
    private var tabBarContainer: NSView!
    private var tabBarStack: NSStackView!
    private var tabBarHeightConstraint: NSLayoutConstraint!
    private var webContainer: NSView!
    private var entryTabs: [EntryTabItem] = []
    private var activeTabIndex: Int = 0
    private var statusItem: NSStatusItem!
    private var popover: NSPopover!
    private var popoverVC: StatusPopoverViewController!
    private var serverProcess: Process?
    private var downloadDestinations: [ObjectIdentifier: URL] = [:]
    private var cachedTailscaleURL: String?
    private var customDownloadDir: String?

    private var activeWebView: WKWebView {
        if activeTabIndex >= 0 && activeTabIndex < entryTabs.count {
            return entryTabs[activeTabIndex].webView
        }
        return webView
    }

    private let port = 8765
    private var localURL: URL { URL(string: "http://127.0.0.1:\(port)")! }

    private var projectDir: String {
        if let dir = Bundle.main.object(forInfoDictionaryKey: "TailscaleDiskProjectDir") as? String, !dir.isEmpty {
            return dir
        }
        return FileManager.default.currentDirectoryPath
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        setupMainMenu()
        setupStatusBar()
        setupWindow()
        ensureBackendRunning { [weak self] in
            DispatchQueue.main.async {
                self?.loadApp()
                self?.refreshPopoverData()
            }
        }
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        if !flag { showWindow() }
        return true
    }

    func applicationWillTerminate(_ notification: Notification) {
        if let proc = serverProcess, proc.isRunning { proc.terminate() }
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        sender.orderOut(nil)
        return false
    }

    private func setupMainMenu() {
        let mainMenu = NSMenu()
        let appItem = NSMenuItem()
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "刷新当前页面", action: #selector(reloadWebView), keyEquivalent: "r")
        appMenu.addItem(NSMenuItem.separator())
        appMenu.addItem(withTitle: "关闭当前标签 / 隐藏窗口", action: #selector(hideWindow), keyEquivalent: "w")
        appMenu.addItem(withTitle: "退出 Tailscale Disk", action: #selector(quitApp), keyEquivalent: "q")
        appItem.submenu = appMenu
        mainMenu.addItem(appItem)

        let editItem = NSMenuItem()
        let editMenu = NSMenu(title: "编辑")
        editMenu.addItem(withTitle: "剪切", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        editMenu.addItem(withTitle: "拷贝", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: "粘贴", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        editMenu.addItem(withTitle: "全选", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editItem.submenu = editMenu
        mainMenu.addItem(editItem)
        NSApp.mainMenu = mainMenu
    }

    private func makeStatusBarIcon(online: Bool) -> NSImage {
        let size = NSSize(width: 20, height: 20)
        let img = NSImage(size: size)
        img.lockFocus()

        if let appIcon = NSApp.applicationIconImage {
            appIcon.draw(in: NSRect(x: 1, y: 1, width: 18, height: 18), from: .zero, operation: .sourceOver, fraction: 1.0)
        }

        // Crisp online/offline status dot in bottom-right corner
        let dotBg = NSRect(x: 12.5, y: 0.5, width: 7, height: 7)
        NSColor(calibratedRed: 0.05, green: 0.08, blue: 0.14, alpha: 0.95).setFill()
        NSBezierPath(ovalIn: dotBg).fill()

        let dotRect = NSRect(x: 13.5, y: 1.5, width: 5, height: 5)
        (online ? NSColor(calibratedRed: 0.13, green: 0.85, blue: 0.45, alpha: 1) : NSColor.systemRed).setFill()
        NSBezierPath(ovalIn: dotRect).fill()

        img.unlockFocus()
        img.isTemplate = false
        return img
    }

    private func setupStatusBar() {
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        if let btn = statusItem.button {
            btn.image = makeStatusBarIcon(online: true)
            btn.toolTip = "Tailscale Disk 私人网盘"
            btn.action = #selector(togglePopover(_:))
            btn.target = self
        }

        popoverVC = StatusPopoverViewController()
        popoverVC.onOpenWindow = { [weak self] in
            self?.popover.performClose(nil)
            self?.showWindow()
        }
        popoverVC.onOpenBrowser = { [weak self] in
            self?.popover.performClose(nil)
            self?.openInBrowser()
        }
        popoverVC.onRefresh = { [weak self] in
            self?.refreshPopoverData()
            self?.webView.reload()
        }
        popoverVC.onRestart = { [weak self] in
            self?.restartBackend()
        }
        popoverVC.onQuit = { [weak self] in
            self?.quitApp()
        }
        popoverVC.onOpenDisk = { [weak self] path in
            self?.popover.performClose(nil)
            NSWorkspace.shared.open(URL(fileURLWithPath: path))
        }

        popover = NSPopover()
        popover.behavior = .transient
        popover.animates = true
        popover.contentViewController = popoverVC
        popover.contentSize = NSSize(width: 332, height: 390)
    }

    @objc private func togglePopover(_ sender: Any?) {
        guard let btn = statusItem.button else { return }
        if popover.isShown {
            popover.performClose(sender)
        } else {
            refreshPopoverData()
            popover.show(relativeTo: btn.bounds, of: btn, preferredEdge: .minY)
            NSApp.activate(ignoringOtherApps: true)
        }
    }

    private func refreshPopoverData() {
        var req = URLRequest(url: URL(string: "http://127.0.0.1:\(port)/api/overview")!)
        req.timeoutInterval = 2.0
        URLSession.shared.dataTask(with: req) { [weak self] data, resp, _ in
            guard let self = self else { return }
            guard let data = data,
                  let http = resp as? HTTPURLResponse, http.statusCode == 200,
                  let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                  let summary = obj["summary"] as? [String: Any] else {
                let empty = OverviewSnapshot(connected: false, onlineDevices: 0, totalDevices: 0, totalBytes: 0, usedBytes: 0, freeBytes: 0, usedPercent: 0, tailscaleURL: nil, devices: [])
                DispatchQueue.main.async {
                    self.statusItem.button?.image = self.makeStatusBarIcon(online: false)
                    self.popoverVC.update(with: empty)
                }
                return
            }

            let urls = obj["access_urls"] as? [String: Any]
            let tsUrl = urls?["tailscale"] as? String
            self.cachedTailscaleURL = tsUrl

            var devSnaps: [DeviceSnapshot] = []
            if let devices = obj["devices"] as? [[String: Any]] {
                for dev in devices {
                    var disks: [DiskSnapshot] = []
                    for dk in (dev["disks"] as? [[String: Any]] ?? []) {
                        disks.append(DiskSnapshot(
                            name: dk["name"] as? String ?? "磁盘",
                            mount: dk["mount"] as? String ?? "-",
                            status: dk["status"] as? String ?? "unknown",
                            usedBytes: dk["used_bytes"] as? Double ?? 0,
                            freeBytes: dk["free_bytes"] as? Double ?? 0,
                            totalBytes: dk["total_bytes"] as? Double ?? 0,
                            browsePath: dk["browse_path"] as? String
                        ))
                    }
                    devSnaps.append(DeviceSnapshot(
                        name: dev["name"] as? String ?? "未知设备",
                        os: dev["os"] as? String ?? "",
                        online: dev["online"] as? Bool ?? false,
                        connectionLabel: dev["connection_label"] as? String ?? "离线",
                        disks: disks
                    ))
                }
            }

            let snap = OverviewSnapshot(
                connected: true,
                onlineDevices: summary["online_devices"] as? Int ?? 0,
                totalDevices: summary["total_devices"] as? Int ?? 0,
                totalBytes: summary["total_bytes"] as? Double ?? 0,
                usedBytes: summary["used_bytes"] as? Double ?? 0,
                freeBytes: summary["free_bytes"] as? Double ?? 0,
                usedPercent: summary["used_percent"] as? Double ?? 0,
                tailscaleURL: tsUrl,
                devices: devSnaps
            )
            DispatchQueue.main.async {
                self.statusItem.button?.image = self.makeStatusBarIcon(online: true)
                self.popoverVC.update(with: snap)
            }
        }.resume()
    }

    private func makeWebViewConfig() -> WKWebViewConfiguration {
        let config = WKWebViewConfiguration()
        config.preferences.setValue(true, forKey: "developerExtrasEnabled")
        if #available(macOS 12.3, *) {
            config.preferences.isElementFullscreenEnabled = true
        } else {
            config.preferences.setValue(true, forKey: "fullScreenEnabled")
        }
        config.userContentController.add(self, name: "tailscaleDisk")
        return config
    }

    private func makeManagedWebView() -> WKWebView {
        let wv = WKWebView(frame: webContainer.bounds, configuration: makeWebViewConfig())
        wv.translatesAutoresizingMaskIntoConstraints = false
        wv.uiDelegate = self
        wv.navigationDelegate = self
        webContainer.addSubview(wv)
        NSLayoutConstraint.activate([
            wv.topAnchor.constraint(equalTo: webContainer.topAnchor),
            wv.bottomAnchor.constraint(equalTo: webContainer.bottomAnchor),
            wv.leadingAnchor.constraint(equalTo: webContainer.leadingAnchor),
            wv.trailingAnchor.constraint(equalTo: webContainer.trailingAnchor),
        ])
        return wv
    }

    private func setupWindow() {
        let rect = NSRect(x: 0, y: 0, width: 1220, height: 820)
        window = NSWindow(
            contentRect: rect,
            styleMask: [.titled, .closable, .miniaturizable, .resizable],
            backing: .buffered,
            defer: false
        )
        window.title = "Tailscale Disk · 私人网盘"
        window.minSize = NSSize(width: 760, height: 540)
        window.center()
        window.delegate = self
        window.backgroundColor = NSColor(red: 11/255, green: 17/255, blue: 32/255, alpha: 1)
        window.appearance = NSAppearance(named: .darkAqua)
        window.collectionBehavior.insert(.fullScreenPrimary)

        guard let contentView = window.contentView else { return }

        tabBarContainer = NSView()
        tabBarContainer.wantsLayer = true
        tabBarContainer.layer?.backgroundColor = NSColor(red: 9/255, green: 14/255, blue: 26/255, alpha: 1).cgColor
        tabBarContainer.translatesAutoresizingMaskIntoConstraints = false
        tabBarContainer.isHidden = true

        let divider = NSView()
        divider.wantsLayer = true
        divider.layer?.backgroundColor = NSColor(calibratedWhite: 1.0, alpha: 0.08).cgColor
        divider.translatesAutoresizingMaskIntoConstraints = false
        tabBarContainer.addSubview(divider)

        tabBarStack = NSStackView()
        tabBarStack.orientation = .horizontal
        tabBarStack.alignment = .centerY
        tabBarStack.spacing = 6
        tabBarStack.translatesAutoresizingMaskIntoConstraints = false
        tabBarContainer.addSubview(tabBarStack)

        webContainer = NSView()
        webContainer.translatesAutoresizingMaskIntoConstraints = false

        contentView.addSubview(tabBarContainer)
        contentView.addSubview(webContainer)

        tabBarHeightConstraint = tabBarContainer.heightAnchor.constraint(equalToConstant: 0)
        NSLayoutConstraint.activate([
            tabBarContainer.topAnchor.constraint(equalTo: contentView.topAnchor),
            tabBarContainer.leadingAnchor.constraint(equalTo: contentView.leadingAnchor),
            tabBarContainer.trailingAnchor.constraint(equalTo: contentView.trailingAnchor),
            tabBarHeightConstraint,

            tabBarStack.leadingAnchor.constraint(equalTo: tabBarContainer.leadingAnchor, constant: 10),
            tabBarStack.trailingAnchor.constraint(lessThanOrEqualTo: tabBarContainer.trailingAnchor, constant: -10),
            tabBarStack.centerYAnchor.constraint(equalTo: tabBarContainer.centerYAnchor),

            divider.leadingAnchor.constraint(equalTo: tabBarContainer.leadingAnchor),
            divider.trailingAnchor.constraint(equalTo: tabBarContainer.trailingAnchor),
            divider.bottomAnchor.constraint(equalTo: tabBarContainer.bottomAnchor),
            divider.heightAnchor.constraint(equalToConstant: 1),

            webContainer.topAnchor.constraint(equalTo: tabBarContainer.bottomAnchor),
            webContainer.bottomAnchor.constraint(equalTo: contentView.bottomAnchor),
            webContainer.leadingAnchor.constraint(equalTo: contentView.leadingAnchor),
            webContainer.trailingAnchor.constraint(equalTo: contentView.trailingAnchor),
        ])

        webView = makeManagedWebView()
        entryTabs = [
            EntryTabItem(key: "local", title: "本机", url: localURL, closable: false, webView: webView)
        ]
        activeTabIndex = 0
        rebuildTabBar()

        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    private func isTailscaleDiskEntry(_ url: URL) -> Bool {
        guard let host = url.host?.lowercased() else { return false }
        let path = url.path
        let isRoot = path.isEmpty || path == "/" || path == "/index.html"
        guard isRoot else { return false }
        if host.hasSuffix(".ts.net") || host == "127.0.0.1" || host == "localhost" {
            return true
        }
        if host.hasPrefix("100.") {
            return true
        }
        return false
    }

    private func openOrSwitchTab(url: URL, title: String? = nil) {
        let hostKey = (url.host ?? url.absoluteString).lowercased()
        let isLocalHost = (hostKey == "127.0.0.1" || hostKey == "localhost")
        let key = isLocalHost ? "local" : hostKey

        if let existingIdx = entryTabs.firstIndex(where: { $0.key == key }) {
            if let t = title, !t.isEmpty, entryTabs[existingIdx].closable {
                entryTabs[existingIdx].title = t
            }
            selectTab(at: existingIdx)
            showWindow()
            return
        }

        let shortHost = hostKey.components(separatedBy: ".").first ?? hostKey
        let tabTitle = (title?.isEmpty == false) ? title! : shortHost
        let wv = makeManagedWebView()
        wv.load(URLRequest(url: url))
        entryTabs.append(EntryTabItem(key: key, title: tabTitle, url: url, closable: true, webView: wv))
        selectTab(at: entryTabs.count - 1)
        showWindow()
    }

    private func selectTab(at index: Int) {
        guard index >= 0 && index < entryTabs.count else { return }
        activeTabIndex = index
        for (i, tab) in entryTabs.enumerated() {
            tab.webView.isHidden = (i != index)
        }
        let current = entryTabs[index]
        window.title = index == 0 ? "Tailscale Disk · 私人网盘" : "Tailscale Disk · \(current.title)"
        rebuildTabBar()
    }

    private func closeTab(at index: Int) {
        guard index > 0 && index < entryTabs.count, entryTabs[index].closable else { return }
        let removed = entryTabs.remove(at: index)
        removed.webView.configuration.userContentController.removeScriptMessageHandler(forName: "tailscaleDisk")
        removed.webView.removeFromSuperview()
        let nextIdx = min(activeTabIndex, entryTabs.count - 1)
        selectTab(at: max(0, nextIdx))
    }

    private func rebuildTabBar() {
        let showBar = entryTabs.count > 1
        tabBarContainer.isHidden = !showBar
        tabBarHeightConstraint.constant = showBar ? 38 : 0
        tabBarStack.arrangedSubviews.forEach { $0.removeFromSuperview() }
        guard showBar else { return }

        for (idx, tab) in entryTabs.enumerated() {
            let pill = EntryTabPillView(
                title: tab.title,
                active: idx == activeTabIndex,
                closable: tab.closable,
                onSelect: { [weak self] in self?.selectTab(at: idx) },
                onClose: tab.closable ? { [weak self] in self?.closeTab(at: idx) } : nil
            )
            tabBarStack.addArrangedSubview(pill)
        }
    }

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.name == "tailscaleDisk",
              let body = message.body as? [String: Any],
              let action = body["action"] as? String else { return }
        if action == "openEntry",
           let urlStr = body["url"] as? String,
           let url = URL(string: urlStr) {
            let title = body["title"] as? String
            DispatchQueue.main.async { [weak self] in
                self?.openOrSwitchTab(url: url, title: title)
            }
        } else if action == "setDownloadDir" {
            let dir = (body["path"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines)
            customDownloadDir = (dir?.isEmpty == false) ? dir : nil
        } else if action == "pickDownloadDir" {
            DispatchQueue.main.async { [weak self] in
                guard let self = self else { return }
                let panel = NSOpenPanel()
                panel.canChooseFiles = false
                panel.canChooseDirectories = true
                panel.canCreateDirectories = true
                panel.allowsMultipleSelection = false
                panel.prompt = "选择下载目录"
                if let cur = self.customDownloadDir, !cur.isEmpty {
                    panel.directoryURL = URL(fileURLWithPath: cur)
                }
                panel.beginSheetModal(for: self.window) { resp in
                    guard resp == .OK, let picked = panel.url?.path else { return }
                    self.customDownloadDir = picked
                    let escaped = picked
                        .replacingOccurrences(of: "\\", with: "\\\\")
                        .replacingOccurrences(of: "'", with: "\\'")
                    self.activeWebView.evaluateJavaScript("window.__onNativeDownloadDirPicked && window.__onNativeDownloadDirPicked('\(escaped)')", completionHandler: nil)
                }
            }
        }
    }

    private func refreshDownloadDirConfig() {
        var req = URLRequest(url: URL(string: "http://127.0.0.1:\(port)/api/download/config")!)
        req.timeoutInterval = 2.0
        URLSession.shared.dataTask(with: req) { [weak self] data, resp, _ in
            guard let data = data,
                  let http = resp as? HTTPURLResponse, http.statusCode == 200,
                  let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                  let resolved = obj["resolved_dir"] as? String, !resolved.isEmpty else { return }
            DispatchQueue.main.async {
                self?.customDownloadDir = resolved
            }
        }.resume()
    }

    private func loadApp() {
        refreshDownloadDirConfig()
        webView.load(URLRequest(url: localURL))
    }

    private func isBackendAlive(completion: @escaping (Bool) -> Void) {
        var req = URLRequest(url: URL(string: "http://127.0.0.1:\(port)/api/overview")!)
        req.timeoutInterval = 1.5
        URLSession.shared.dataTask(with: req) { _, resp, _ in
            if let http = resp as? HTTPURLResponse, http.statusCode == 200 { completion(true) }
            else { completion(false) }
        }.resume()
    }

    private func ensureBackendRunning(ready: @escaping () -> Void) {
        isBackendAlive { [weak self] alive in
            guard let self = self else { return }
            if alive { ready(); return }
            self.startBackendProcess()
            DispatchQueue.global().async {
                for _ in 0..<25 {
                    Thread.sleep(forTimeInterval: 0.2)
                    let sem = DispatchSemaphore(value: 0)
                    var ok = false
                    self.isBackendAlive { res in ok = res; sem.signal() }
                    sem.wait()
                    if ok { ready(); return }
                }
                ready()
            }
        }
    }

    private func startBackendProcess() {
        let serverScript = (projectDir as NSString).appendingPathComponent("server.py")
        guard FileManager.default.fileExists(atPath: serverScript) else { return }
        let pythonCandidates = ["/opt/homebrew/bin/python3", "/usr/local/bin/python3", "/usr/bin/python3"]
        let pythonPath = pythonCandidates.first { FileManager.default.isExecutableFile(atPath: $0) } ?? "/usr/bin/python3"

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: pythonPath)
        proc.arguments = [serverScript]
        proc.currentDirectoryURL = URL(fileURLWithPath: projectDir)
        var env = ProcessInfo.processInfo.environment
        env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
        proc.environment = env
        proc.standardOutput = FileHandle.nullDevice
        proc.standardError = FileHandle.nullDevice
        try? proc.run()
        serverProcess = proc
    }

    @objc private func showWindow() {
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    @objc private func hideWindow() {
        if activeTabIndex > 0 && activeTabIndex < entryTabs.count && entryTabs[activeTabIndex].closable {
            closeTab(at: activeTabIndex)
        } else {
            window.orderOut(nil)
        }
    }

    @objc private func reloadWebView() {
        activeWebView.reload()
    }

    @objc private func openInBrowser() {
        if let ts = cachedTailscaleURL, let url = URL(string: ts) {
            NSWorkspace.shared.open(url)
        } else {
            NSWorkspace.shared.open(localURL)
        }
    }

    @objc private func restartBackend() {
        if let proc = serverProcess, proc.isRunning {
            proc.terminate()
            serverProcess = nil
        }
        DispatchQueue.global().asyncAfter(deadline: .now() + 0.4) { [weak self] in
            self?.ensureBackendRunning {
                DispatchQueue.main.async {
                    self?.webView.reload()
                    self?.refreshPopoverData()
                }
            }
        }
    }

    @objc private func quitApp() { NSApp.terminate(nil) }

    // MARK: - WKUIDelegate & WKDownloadDelegate
    func webView(_ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters, initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping ([URL]?) -> Void) {
        let panel = NSOpenPanel()
        panel.canChooseFiles = true
        panel.canChooseDirectories = parameters.allowsDirectories
        panel.allowsMultipleSelection = parameters.allowsMultipleSelection
        panel.beginSheetModal(for: webView.window ?? window) { response in
            completionHandler(response == .OK ? panel.urls : nil)
        }
    }

    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String, initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
        let alert = NSAlert()
        alert.messageText = "确认操作"
        alert.informativeText = message
        alert.addButton(withTitle: "确定")
        alert.addButton(withTitle: "取消")
        completionHandler(alert.runModal() == .alertFirstButtonReturn)
    }

    func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String, initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping () -> Void) {
        let alert = NSAlert()
        alert.messageText = "提示"
        alert.informativeText = message
        alert.addButton(withTitle: "好")
        alert.runModal()
        completionHandler()
    }

    func webView(_ webView: WKWebView, runJavaScriptTextInputPanelWithPrompt prompt: String, defaultText: String?, initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (String?) -> Void) {
        let alert = NSAlert()
        alert.messageText = "输入"
        alert.informativeText = prompt
        alert.addButton(withTitle: "确定")
        alert.addButton(withTitle: "取消")
        let input = NSTextField(frame: NSRect(x: 0, y: 0, width: 280, height: 24))
        input.stringValue = defaultText ?? ""
        alert.accessoryView = input
        alert.window.initialFirstResponder = input
        if alert.runModal() == .alertFirstButtonReturn {
            completionHandler(input.stringValue)
        } else {
            completionHandler(nil)
        }
    }

    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration, for navigationAction: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let url = navigationAction.request.url {
            if isTailscaleDiskEntry(url) {
                openOrSwitchTab(url: url)
            } else {
                NSWorkspace.shared.open(url)
            }
        }
        return nil
    }

    func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction, decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        if navigationAction.shouldPerformDownload { decisionHandler(.download); return }
        if let url = navigationAction.request.url, url.path == "/api/download", !(url.query?.contains("inline=1") ?? false) {
            decisionHandler(.download); return
        }
        decisionHandler(.allow)
    }

    func webView(_ webView: WKWebView, decidePolicyFor navigationResponse: WKNavigationResponse, decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
        if let resp = navigationResponse.response as? HTTPURLResponse,
           let disp = resp.value(forHTTPHeaderField: "Content-Disposition"),
           disp.lowercased().contains("attachment") {
            decisionHandler(.download); return
        }
        decisionHandler(.allow)
    }

    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) { download.delegate = self }
    func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) { download.delegate = self }

    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse, suggestedFilename: String, completionHandler: @escaping (URL?) -> Void) {
        let fallbackDir = FileManager.default.urls(for: .downloadsDirectory, in: .userDomainMask).first!
        var downloadsDir = fallbackDir
        if let custom = customDownloadDir, !custom.isEmpty {
            let customURL = URL(fileURLWithPath: (custom as NSString).expandingTildeInPath, isDirectory: true)
            try? FileManager.default.createDirectory(at: customURL, withIntermediateDirectories: true)
            var isDir: ObjCBool = false
            if FileManager.default.fileExists(atPath: customURL.path, isDirectory: &isDir), isDir.boolValue {
                downloadsDir = customURL
            }
        }
        var dest = downloadsDir.appendingPathComponent(suggestedFilename)
        var counter = 1
        while FileManager.default.fileExists(atPath: dest.path) {
            let base = (suggestedFilename as NSString).deletingPathExtension
            let ext = (suggestedFilename as NSString).pathExtension
            dest = downloadsDir.appendingPathComponent(ext.isEmpty ? "\(base) (\(counter))" : "\(base) (\(counter)).\(ext)")
            counter += 1
        }
        downloadDestinations[ObjectIdentifier(download)] = dest
        completionHandler(dest)
    }

    func downloadDidFinish(_ download: WKDownload) {
        if let dest = downloadDestinations.removeValue(forKey: ObjectIdentifier(download)) {
            NSWorkspace.shared.activateFileViewerSelecting([dest])
        }
    }
}

let app = NSApplication.shared
app.setActivationPolicy(.regular)
let delegate = AppDelegate()
app.delegate = delegate
app.run()
