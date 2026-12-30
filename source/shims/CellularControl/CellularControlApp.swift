import AppKit
import Combine
import SwiftUI
import WidgetKit

final class CellularStore: ObservableObject {
    @Published var status = CellularStatus()
    @Published var settingsReloadNonce: Int = 0
    private var timer: Timer?
    private let ipcQueue = DispatchQueue(label: "com.macosonipad.cellular.ipc", qos: .userInitiated)
    private var pendingTarget: (enabled: Bool, until: Date)?
    private var lastReloadedControl: (isOn: Bool, state: String)?
    private var controlNeedsReload = false
    private var trackingObserver: NSObjectProtocol?
    private var pendingVisibilityReload: DispatchWorkItem?
    var isOwnMenuOpen: Bool = false

    init() {
        DispatchQueue.global(qos: .utility).async {
            ControlCenterSeeder.seedIfNeeded()
        }
        refresh()
        let t = Timer(timeInterval: 3.0, repeats: true) { [weak self] _ in
            self?.refresh()
        }
        RunLoop.main.add(t, forMode: .common)
        timer = t
        let center = CFNotificationCenterGetDarwinNotifyCenter()
        let observer = Unmanaged.passUnretained(self).toOpaque()
        CFNotificationCenterAddObserver(
            center,
            observer,
            { _, observer, _, _, _ in
                guard let observer else { return }
                let store = Unmanaged<CellularStore>.fromOpaque(observer).takeUnretainedValue()
                DispatchQueue.main.async {
                    store.refresh()
                }
            },
            CellularIPC.notifyName as CFString,
            nil,
            .deliverImmediately
        )

        // chronod blocks ControlCenter.reloadControls from background LSUIElement apps while
        // Control Center is closed ("blocked reload request for non-visible control").
        // Control Center posts beginMenuTrackingNotification when opened and marks its controls
        // VisibleSettled ~110ms later — flush any pending reload right after it becomes visible.
        trackingObserver = DistributedNotificationCenter.default().addObserver(
            forName: NSNotification.Name("com.apple.HIToolbox.beginMenuTrackingNotification"),
            object: nil,
            queue: .main
        ) { [weak self] _ in
            self?.handleMenuTrackingBegan()
        }
    }

    deinit {
        timer?.invalidate()
        pendingVisibilityReload?.cancel()
        if let trackingObserver {
            DistributedNotificationCenter.default().removeObserver(trackingObserver)
        }
        let center = CFNotificationCenterGetDarwinNotifyCenter()
        CFNotificationCenterRemoveEveryObserver(center, Unmanaged.passUnretained(self).toOpaque())
    }

    private static func isControlCenterPopupVisible() -> Bool {
        let ccPIDs = Set(
            NSRunningApplication.runningApplications(withBundleIdentifier: "com.apple.controlcenter")
                .map { Int($0.processIdentifier) }
        )
        guard !ccPIDs.isEmpty,
              let list = CGWindowListCopyWindowInfo([.optionOnScreenOnly], kCGNullWindowID) as? [[String: Any]] else {
            return false
        }
        for info in list {
            guard let pid = info[kCGWindowOwnerPID as String] as? Int,
                  ccPIDs.contains(pid),
                  let bounds = info[kCGWindowBounds as String] as? [String: Any],
                  let height = bounds["Height"] as? Double,
                  height > 80
            else { continue }
            return true
        }
        return false
    }

    private func handleMenuTrackingBegan() {
        guard controlNeedsReload, !isOwnMenuOpen else { return }
        pendingVisibilityReload?.cancel()
        let work = DispatchWorkItem { [weak self] in
            guard let self, self.controlNeedsReload, !self.isOwnMenuOpen else { return }
            guard Self.isControlCenterPopupVisible() else { return }
            self.controlNeedsReload = false
            ControlCenter.shared.reloadControls(ofKind: CellularIPC.controlKind)
        }
        pendingVisibilityReload = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.16, execute: work)
    }

    private func requestControlReload() {
        if Self.isControlCenterPopupVisible() {
            controlNeedsReload = false
            ControlCenter.shared.reloadControls(ofKind: CellularIPC.controlKind)
        } else {
            // Mark dirty so we flush immediately when Control Center opens, AND still hint chronod now.
            controlNeedsReload = true
            ControlCenter.shared.reloadControls(ofKind: CellularIPC.controlKind)
        }
    }

    private func applyFetchedStatus(_ st: CellularStatus, forceReloadControl: Bool = false) {
        var effective = st
        if let pending = pendingTarget {
            if st.isOn == pending.enabled || Date() >= pending.until {
                pendingTarget = nil
            } else {
                // Keep optimistic toggle state while basebandd finishes enable/disable.
                effective.enabled = pending.enabled
                if pending.enabled {
                    effective.service_active = true
                }
            }
        }

        if self.status != effective {
            self.status = effective
        }

        let newControl = (isOn: st.isOn, state: st.state)
        let controlChanged = forceReloadControl ||
            lastReloadedControl == nil ||
            lastReloadedControl!.isOn != newControl.isOn ||
            lastReloadedControl!.state != newControl.state
        if controlChanged {
            lastReloadedControl = newControl
            requestControlReload()
        }
    }

    func refresh() {
        ipcQueue.async { [weak self] in
            let st = CellularIPC.fetchStatus()
            DispatchQueue.main.async {
                self?.applyFetchedStatus(st)
            }
        }
    }

    func setEnabled(_ enabled: Bool) {
        // Optimistically update UI across Menu Bar & Settings immediately so toggles feel instant
        // and never snap back while basebandd tears down / starts up pdp_ip0.
        pendingTarget = (enabled: enabled, until: Date().addingTimeInterval(2.5))
        var optimistic = status
        optimistic.enabled = enabled
        if enabled {
            optimistic.service_active = true
            if optimistic.state == "disabled" {
                optimistic.state = "connecting"
            }
        } else {
            optimistic.state = "disabled"
        }
        status = optimistic

        ipcQueue.async { [weak self] in
            _ = CellularIPC.sendCommand(enabled ? "enable" : "disable")
            let st = CellularIPC.fetchStatus()
            DispatchQueue.main.async {
                self?.applyFetchedStatus(st, forceReloadControl: true)
            }
        }
    }

    func saveConfig(apn: String, ipFamily: UInt32, username: String, password: String, authType: UInt32, allowRoaming: Bool, apnChanged: Bool, roamingChanged: Bool) {
        let a = apn.trimmingCharacters(in: .whitespacesAndNewlines)
        let u = username.trimmingCharacters(in: .whitespacesAndNewlines)
        let p = password.trimmingCharacters(in: .whitespacesAndNewlines)
        ipcQueue.async { [weak self] in
            if roamingChanged {
                _ = CellularIPC.sendCommand("set-roaming \(allowRoaming ? 1 : 0)")
            }
            if apnChanged {
                _ = CellularIPC.sendCommand("set-apn \(a.isEmpty ? "-" : a) \(ipFamily) \(u.isEmpty ? "-" : u) \(p.isEmpty ? "-" : p) \(authType)")
            }
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { self?.refresh() }
        }
    }
}

private let kMenuWidth: CGFloat = 310
private let kMenuInset: CGFloat = 14

private final class MenuHeaderView: NSView {
    private let titleLabel: NSTextField
    private let toggleSwitch: NSSwitch
    private let onToggle: (Bool) -> Void
    private var lastUserToggleAt: Date = .distantPast

    init(onToggle: @escaping (Bool) -> Void) {
        self.onToggle = onToggle
        self.titleLabel = NSTextField(labelWithString: L("Cellular Data"))
        self.toggleSwitch = NSSwitch()
        super.init(frame: NSRect(x: 0, y: 0, width: kMenuWidth, height: 30))

        titleLabel.font = .systemFont(ofSize: 13, weight: .semibold)
        titleLabel.textColor = .labelColor
        titleLabel.translatesAutoresizingMaskIntoConstraints = false

        toggleSwitch.controlSize = .regular
        toggleSwitch.target = self
        toggleSwitch.action = #selector(switchChanged)
        toggleSwitch.translatesAutoresizingMaskIntoConstraints = false

        addSubview(titleLabel)
        addSubview(toggleSwitch)

        NSLayoutConstraint.activate([
            titleLabel.leadingAnchor.constraint(equalTo: leadingAnchor, constant: kMenuInset),
            titleLabel.centerYAnchor.constraint(equalTo: centerYAnchor),
            toggleSwitch.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -kMenuInset),
            toggleSwitch.centerYAnchor.constraint(equalTo: centerYAnchor),
            toggleSwitch.leadingAnchor.constraint(greaterThanOrEqualTo: titleLabel.trailingAnchor, constant: 10),
        ])
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError() }

    var isAnimatingUserToggle: Bool {
        Date().timeIntervalSince(lastUserToggleAt) < 0.35
    }

    func update(status: CellularStatus, force: Bool = false) {
        // Never overwrite NSSwitch.state while its native Liquid Glass slide animation is running.
        if !force && Date().timeIntervalSince(lastUserToggleAt) < 0.45 {
            return
        }
        let desired: NSControl.StateValue = status.isOn ? .on : .off
        if toggleSwitch.state != desired {
            toggleSwitch.state = desired
        }
    }

    func resetTrackingState() {
        // Cycling isEnabled cancels any gesture recognizer left incomplete if the menu closed mid-drag.
        toggleSwitch.isEnabled = false
        toggleSwitch.isEnabled = true
    }

    @objc private func switchChanged() {
        lastUserToggleAt = Date()
        onToggle(toggleSwitch.state == .on)
    }
}

private final class MenuStatusView: NSView {
    private let badgeView = NSView()
    private let symbolView = NSImageView()
    private let primaryLabel = NSTextField(labelWithString: "")
    private let secondaryLabel = NSTextField(labelWithString: "")
    private let ratPill = NSView()
    private let ratLabel = NSTextField(labelWithString: "")
    private var lastStatus = CellularStatus()

    override init(frame frameRect: NSRect) {
        super.init(frame: NSRect(x: 0, y: 0, width: kMenuWidth, height: 46))
        setupViews()
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError() }

    private func setupViews() {
        badgeView.wantsLayer = true
        badgeView.layer?.cornerRadius = 14
        badgeView.translatesAutoresizingMaskIntoConstraints = false

        symbolView.imageScaling = .scaleNone
        symbolView.translatesAutoresizingMaskIntoConstraints = false
        badgeView.addSubview(symbolView)

        primaryLabel.font = .systemFont(ofSize: 13, weight: .medium)
        primaryLabel.textColor = .labelColor
        primaryLabel.lineBreakMode = .byTruncatingTail
        primaryLabel.maximumNumberOfLines = 1
        primaryLabel.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)

        secondaryLabel.font = .systemFont(ofSize: 11, weight: .regular)
        secondaryLabel.textColor = .secondaryLabelColor
        secondaryLabel.lineBreakMode = .byTruncatingTail
        secondaryLabel.maximumNumberOfLines = 1
        secondaryLabel.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)

        let textStack = NSStackView(views: [primaryLabel, secondaryLabel])
        textStack.orientation = .vertical
        textStack.alignment = .leading
        textStack.spacing = 2
        textStack.translatesAutoresizingMaskIntoConstraints = false

        ratPill.wantsLayer = true
        ratPill.layer?.cornerRadius = 9
        ratPill.translatesAutoresizingMaskIntoConstraints = false

        let baseFont = NSFont.systemFont(ofSize: 11, weight: .semibold)
        if let roundedDesc = baseFont.fontDescriptor.withDesign(.rounded),
           let roundedFont = NSFont(descriptor: roundedDesc, size: 11) {
            ratLabel.font = roundedFont
        } else {
            ratLabel.font = baseFont
        }
        ratLabel.textColor = .secondaryLabelColor
        ratLabel.translatesAutoresizingMaskIntoConstraints = false
        ratPill.addSubview(ratLabel)

        addSubview(badgeView)
        addSubview(textStack)
        addSubview(ratPill)

        NSLayoutConstraint.activate([
            badgeView.leadingAnchor.constraint(equalTo: leadingAnchor, constant: kMenuInset),
            badgeView.centerYAnchor.constraint(equalTo: centerYAnchor),
            badgeView.widthAnchor.constraint(equalToConstant: 28),
            badgeView.heightAnchor.constraint(equalToConstant: 28),

            symbolView.centerXAnchor.constraint(equalTo: badgeView.centerXAnchor),
            symbolView.centerYAnchor.constraint(equalTo: badgeView.centerYAnchor),

            textStack.leadingAnchor.constraint(equalTo: badgeView.trailingAnchor, constant: 10),
            textStack.centerYAnchor.constraint(equalTo: centerYAnchor),
            textStack.trailingAnchor.constraint(lessThanOrEqualTo: ratPill.leadingAnchor, constant: -8),

            ratPill.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -kMenuInset),
            ratPill.centerYAnchor.constraint(equalTo: centerYAnchor),
            ratLabel.leadingAnchor.constraint(equalTo: ratPill.leadingAnchor, constant: 7),
            ratLabel.trailingAnchor.constraint(equalTo: ratPill.trailingAnchor, constant: -7),
            ratLabel.topAnchor.constraint(equalTo: ratPill.topAnchor, constant: 2),
            ratLabel.bottomAnchor.constraint(equalTo: ratPill.bottomAnchor, constant: -2),
        ])
    }

    override func viewDidChangeEffectiveAppearance() {
        super.viewDidChangeEffectiveAppearance()
        applyLayerColors()
    }

    func update(status: CellularStatus) {
        lastStatus = status

        if !status.isOn {
            primaryLabel.stringValue = L("Cellular Data")
            secondaryLabel.stringValue = status.stateLabel
        } else {
            primaryLabel.stringValue = status.carrier.isEmpty ? status.stateLabel : status.localizedCarrier
            secondaryLabel.stringValue = status.stateLabel
        }

        let cfg = NSImage.SymbolConfiguration(pointSize: 13, weight: .semibold)
        if let sym = NSImage(systemSymbolName: status.symbolName, accessibilityDescription: nil)?
            .withSymbolConfiguration(cfg) {
            sym.isTemplate = true
            symbolView.image = sym
        }
        symbolView.contentTintColor = status.isOn ? .white : .secondaryLabelColor

        ratPill.isHidden = !status.isConnected
        if status.isConnected {
            ratLabel.stringValue = status.rat.isEmpty ? "LTE" : status.rat
        }

        applyLayerColors()
    }

    private func applyLayerColors() {
        effectiveAppearance.performAsCurrentDrawingAppearance {
            let badgeColor: NSColor
            if !lastStatus.isOn {
                badgeColor = NSColor.labelColor.withAlphaComponent(0.10)
            } else {
                switch lastStatus.state {
                case "connected":
                    badgeColor = .systemGreen
                case "connecting", "searching", "registered":
                    badgeColor = .systemOrange
                case "error", "no_sim":
                    badgeColor = .systemRed
                default:
                    badgeColor = NSColor.labelColor.withAlphaComponent(0.14)
                }
            }
            badgeView.layer?.backgroundColor = badgeColor.cgColor
            ratPill.layer?.backgroundColor = NSColor.labelColor.withAlphaComponent(0.07).cgColor
        }
    }
}

private final class MenuDetailsView: NSView {
    private let stack = NSStackView()
    private let apnRow: (row: NSView, value: NSTextField)
    private let ipRow: (row: NSView, value: NSTextField)
    private let dnsRow: (row: NSView, value: NSTextField)
    private let usageRow: (row: NSView, value: NSTextField)

    override init(frame frameRect: NSRect) {
        apnRow = MenuDetailsView.makeRow(label: L("APN"))
        ipRow = MenuDetailsView.makeRow(label: L("IP Address"))
        dnsRow = MenuDetailsView.makeRow(label: L("DNS"))
        usageRow = MenuDetailsView.makeRow(label: L("Data Usage"))
        super.init(frame: NSRect(x: 0, y: 0, width: kMenuWidth, height: 85))

        stack.orientation = .vertical
        stack.alignment = .width
        stack.spacing = 5
        stack.translatesAutoresizingMaskIntoConstraints = false
        stack.addArrangedSubview(apnRow.row)
        stack.addArrangedSubview(ipRow.row)
        stack.addArrangedSubview(dnsRow.row)
        stack.addArrangedSubview(usageRow.row)
        addSubview(stack)

        NSLayoutConstraint.activate([
            stack.leadingAnchor.constraint(equalTo: leadingAnchor, constant: kMenuInset),
            stack.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -kMenuInset),
            stack.topAnchor.constraint(equalTo: topAnchor, constant: 2),
            stack.bottomAnchor.constraint(equalTo: bottomAnchor, constant: -8),
        ])
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError() }

    private static func makeRow(label: String) -> (row: NSView, value: NSTextField) {
        let row = NSView()
        row.translatesAutoresizingMaskIntoConstraints = false

        let lbl = NSTextField(labelWithString: label)
        lbl.font = .systemFont(ofSize: 12, weight: .regular)
        lbl.textColor = .secondaryLabelColor
        lbl.translatesAutoresizingMaskIntoConstraints = false

        let val = NSTextField(labelWithString: "")
        val.font = .monospacedDigitSystemFont(ofSize: 12, weight: .regular)
        val.textColor = .labelColor
        val.alignment = .right
        val.lineBreakMode = .byTruncatingTail
        val.maximumNumberOfLines = 1
        val.translatesAutoresizingMaskIntoConstraints = false

        row.addSubview(lbl)
        row.addSubview(val)
        NSLayoutConstraint.activate([
            row.heightAnchor.constraint(equalToConstant: 16),
            lbl.leadingAnchor.constraint(equalTo: row.leadingAnchor),
            lbl.centerYAnchor.constraint(equalTo: row.centerYAnchor),
            val.trailingAnchor.constraint(equalTo: row.trailingAnchor),
            val.centerYAnchor.constraint(equalTo: row.centerYAnchor),
            val.leadingAnchor.constraint(greaterThanOrEqualTo: lbl.trailingAnchor, constant: 12),
        ])
        return (row, val)
    }

    func update(status: CellularStatus) {
        apnRow.value.stringValue = status.apn.isEmpty ? L("Automatic") : status.apn
        ipRow.value.stringValue = status.ip4
        let hasDNS = !status.dns1.isEmpty
        dnsRow.row.isHidden = !hasDNS
        if hasDNS {
            dnsRow.value.stringValue = status.dns2.isEmpty
                ? status.dns1
                : "\(status.dns1), \(status.dns2)"
        }
        usageRow.value.stringValue = "↓ \(CellularIPC.formatBytes(status.rx_bytes))  ↑ \(CellularIPC.formatBytes(status.tx_bytes))"

        let visibleRows: CGFloat = hasDNS ? 4 : 3
        let height: CGFloat = 2 + (visibleRows * 16) + ((visibleRows - 1) * 5) + 8
        if abs(frame.size.height - height) > 0.5 || abs(frame.size.width - kMenuWidth) > 0.5 {
            setFrameSize(NSSize(width: kMenuWidth, height: height))
        }
    }
}

struct SettingsView: View {
    @ObservedObject var store: CellularStore
    let onClose: () -> Void

    @State private var apn = ""
    @State private var username = ""
    @State private var password = ""
    @State private var authType: UInt32 = 0
    @State private var ipFamily: UInt32 = 3
    @State private var allowRoaming = false

    // Original values captured on open so clicking Save without edits never triggers a reconnect.
    @State private var origApn = ""
    @State private var origUsername = ""
    @State private var origAuthType: UInt32 = 0
    @State private var origIpFamily: UInt32 = 3
    @State private var origAllowRoaming = false

    private var liveEnabledBinding: Binding<Bool> {
        Binding(
            get: { store.status.isOn },
            set: { newValue in
                if newValue != store.status.isOn {
                    store.setEnabled(newValue)
                }
            }
        )
    }

    private var isAlreadyAutomatic: Bool {
        apn.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty &&
        username.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty &&
        password.isEmpty &&
        authType == 0 &&
        ipFamily == 3
    }

    // Non-scrolling native macOS System Settings grouped-card layout:
    // - Zero NSScrollView (prevents touch-drag PerfRegulatorStart abort on iPadOS kernel).
    // - Exact 14pt horizontal inset shared by section titles, row labels, dividers, and trailing controls.
    // - Standard macOS dialog footer: Reset to Automatic (left) + Cancel / OK (right), closing on commit.
    var body: some View {
        VStack(alignment: .leading, spacing: 20) {
            settingsSection(title: L("Connection & Roaming")) {
                VStack(spacing: 0) {
                    settingsRow(label: L("Cellular Data")) {
                        Toggle("", isOn: liveEnabledBinding)
                            .toggleStyle(.switch)
                            .controlSize(.small)
                            .labelsHidden()
                            .fixedSize()
                    }
                    rowDivider
                    settingsRow(label: L("Data Roaming")) {
                        Toggle("", isOn: $allowRoaming)
                            .toggleStyle(.switch)
                            .controlSize(.small)
                            .labelsHidden()
                            .fixedSize()
                    }
                    rowDivider
                    settingsRow(label: L("IP Protocol")) {
                        nativeDropdown(
                            selectionLabel: ipFamilyLabel(ipFamily),
                            options: [
                                (UInt32(3), L("IPv4 & IPv6 (Automatic)")),
                                (UInt32(1), L("IPv4 Only")),
                                (UInt32(2), L("IPv6 Only")),
                            ],
                            selection: $ipFamily
                        )
                    }
                }
            }

            settingsSection(title: L("Cellular Data Network")) {
                VStack(spacing: 0) {
                    settingsRow(label: L("APN")) {
                        TextField("", text: $apn, prompt: Text(L("Automatic (Carrier Default)")))
                            .textFieldStyle(.plain)
                            .multilineTextAlignment(.trailing)
                            .font(.system(size: 13))
                            .frame(maxWidth: 240, alignment: .trailing)
                    }
                    rowDivider
                    settingsRow(label: L("Username")) {
                        TextField("", text: $username, prompt: Text(L("Optional")))
                            .textFieldStyle(.plain)
                            .multilineTextAlignment(.trailing)
                            .font(.system(size: 13))
                            .frame(maxWidth: 240, alignment: .trailing)
                    }
                    rowDivider
                    settingsRow(label: L("Password")) {
                        SecureField("", text: $password, prompt: Text(L("Optional")))
                            .textFieldStyle(.plain)
                            .multilineTextAlignment(.trailing)
                            .font(.system(size: 13))
                            .frame(maxWidth: 240, alignment: .trailing)
                    }
                    rowDivider
                    settingsRow(label: L("Authentication")) {
                        nativeDropdown(
                            selectionLabel: authTypeLabel(authType),
                            options: [
                                (UInt32(0), L("None")),
                                (UInt32(1), "PAP"),
                                (UInt32(2), "CHAP"),
                            ],
                            selection: $authType
                        )
                    }
                }
            }

            HStack(spacing: 10) {
                Button(L("Reset to Automatic")) {
                    apn = ""
                    username = ""
                    password = ""
                    authType = 0
                    ipFamily = 3
                }
                .disabled(isAlreadyAutomatic)

                Spacer()

                Button(L("Cancel")) {
                    onClose()
                }
                .keyboardShortcut(.cancelAction)

                Button(L("Save")) {
                    commitAndClose()
                }
                .keyboardShortcut(.defaultAction)
                .buttonStyle(.borderedProminent)
            }
            .padding(.top, 2)
        }
        .padding(.top, 20)
        .padding(.horizontal, 20)
        .padding(.bottom, 18)
        .frame(width: 480)
        .background(Color(nsColor: .windowBackgroundColor))
        .fixedSize()
        .onAppear {
            loadFromStore()
        }
        .onChange(of: store.settingsReloadNonce) { _, _ in
            loadFromStore()
        }
    }

    private var rowDivider: some View {
        Divider()
            .padding(.horizontal, 14)
    }

    private func settingsSection<Content: View>(title: String, @ViewBuilder content: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(title)
                .font(.system(size: 12, weight: .semibold))
                .foregroundStyle(.secondary)
                .padding(.leading, 14)
            content()
                .background(
                    RoundedRectangle(cornerRadius: 10, style: .continuous)
                        .fill(Color(nsColor: .controlBackgroundColor))
                )
                .overlay(
                    RoundedRectangle(cornerRadius: 10, style: .continuous)
                        .stroke(Color(nsColor: .separatorColor).opacity(0.45), lineWidth: 0.5)
                )
        }
    }

    private func settingsRow<Control: View>(label: String, @ViewBuilder control: () -> Control) -> some View {
        HStack(alignment: .center, spacing: 12) {
            Text(label)
                .font(.system(size: 13))
                .foregroundStyle(.primary)
                .fixedSize(horizontal: true, vertical: false)
            Spacer(minLength: 16)
            control()
        }
        .padding(.horizontal, 14)
        .frame(minHeight: 38)
    }

    private func ipFamilyLabel(_ v: UInt32) -> String {
        switch v {
        case 1: return L("IPv4 Only")
        case 2: return L("IPv6 Only")
        default: return L("IPv4 & IPv6 (Automatic)")
        }
    }

    private func authTypeLabel(_ v: UInt32) -> String {
        switch v {
        case 1: return "PAP"
        case 2: return "CHAP"
        default: return L("None")
        }
    }

    private func nativeDropdown<T: Hashable>(
        selectionLabel: String,
        options: [(T, String)],
        selection: Binding<T>
    ) -> some View {
        Menu {
            ForEach(options, id: \.0) { value, title in
                Button {
                    selection.wrappedValue = value
                } label: {
                    if selection.wrappedValue == value {
                        Label(title, systemImage: "checkmark")
                    } else {
                        Text(title)
                    }
                }
            }
        } label: {
            // Single interpolated Text keeps the chevron strictly on the trailing edge in AppKit Menu.
            Text("\(Text(selectionLabel).font(.system(size: 13)).foregroundStyle(.primary))  \(Text(Image(systemName: "chevron.up.chevron.down")).font(.system(size: 10, weight: .semibold)).foregroundStyle(.secondary).baselineOffset(0.5))")
                .contentShape(Rectangle())
        }
        .menuStyle(.borderlessButton)
        .menuIndicator(.hidden)
        .fixedSize()
    }

    private func loadFromStore() {
        let st = CellularIPC.fetchStatus()
        apn = st.configured_apn
        username = st.username
        password = ""
        authType = st.auth_type
        ipFamily = st.ip_family == 0 ? 3 : st.ip_family
        allowRoaming = st.allow_roaming

        origApn = apn
        origUsername = username
        origAuthType = authType
        origIpFamily = ipFamily
        origAllowRoaming = allowRoaming
    }

    private func commitAndClose() {
        let trimmedApn = apn.trimmingCharacters(in: .whitespacesAndNewlines)
        let trimmedUser = username.trimmingCharacters(in: .whitespacesAndNewlines)
        let apnChanged = (trimmedApn != origApn) ||
                         (trimmedUser != origUsername) ||
                         !password.isEmpty ||
                         (authType != origAuthType) ||
                         (ipFamily != origIpFamily)
        let roamingChanged = (allowRoaming != origAllowRoaming)

        if apnChanged || roamingChanged {
            store.saveConfig(
                apn: trimmedApn,
                ipFamily: ipFamily,
                username: trimmedUser,
                password: password,
                authType: authType,
                allowRoaming: allowRoaming,
                apnChanged: apnChanged,
                roamingChanged: roamingChanged
            )
        }
        onClose()
    }
}

private func menuBarSymbolImage(named name: String) -> NSImage {
    // Native macOS Control Center menu bar icons are ~15.5pt medium.
    let cfg = NSImage.SymbolConfiguration(pointSize: 15.5, weight: .medium)
    if let base = NSImage(systemSymbolName: name, accessibilityDescription: L("Cellular Data")),
       let sized = base.withSymbolConfiguration(cfg) {
        sized.isTemplate = true
        return sized
    }
    let fallback = NSImage(systemSymbolName: name, accessibilityDescription: L("Cellular Data")) ?? NSImage()
    fallback.isTemplate = true
    return fallback
}

final class AppDelegate: NSObject, NSApplicationDelegate, NSMenuDelegate, NSWindowDelegate {
    private let store = CellularStore()
    private var cancellable: AnyCancellable?
    private var statusItem: NSStatusItem!
    private let menu = NSMenu()

    private lazy var headerView = MenuHeaderView { [weak self] enabled in
        self?.store.setEnabled(enabled)
    }
    private let statusView = MenuStatusView()
    private let detailsView = MenuDetailsView()
    private let detailsItem = NSMenuItem()
    private var settingsWindow: NSWindow?
    private var deferredDetailsWork: DispatchWorkItem?

    func applicationDidFinishLaunching(_ notification: Notification) {
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        if let button = statusItem.button {
            button.image = menuBarSymbolImage(named: store.status.symbolName)
        }

        menu.delegate = self
        menu.autoenablesItems = false
        menu.minimumWidth = kMenuWidth

        let headerItem = NSMenuItem()
        headerItem.view = headerView
        menu.addItem(headerItem)

        menu.addItem(.separator())

        let statusRowItem = NSMenuItem()
        statusRowItem.view = statusView
        menu.addItem(statusRowItem)

        detailsItem.view = detailsView
        detailsItem.isHidden = true
        menu.addItem(detailsItem)

        menu.addItem(.separator())

        let cellularSettingsItem = NSMenuItem(
            title: L("Cellular Settings…"),
            action: #selector(openCellularSettings),
            keyEquivalent: ""
        )
        cellularSettingsItem.target = self
        cellularSettingsItem.isEnabled = true
        menu.addItem(cellularSettingsItem)

        let networkSettingsItem = NSMenuItem(
            title: L("Network Settings…"),
            action: #selector(openNetworkSettings),
            keyEquivalent: ""
        )
        networkSettingsItem.target = self
        networkSettingsItem.isEnabled = true
        menu.addItem(networkSettingsItem)

        statusItem.menu = menu

        cancellable = store.$status
            .receive(on: DispatchQueue.main)
            .sink { [weak self] st in
                self?.applyStatus(st)
            }
        applyStatus(store.status)
    }

    func menuWillOpen(_ menu: NSMenu) {
        store.isOwnMenuOpen = true
        deferredDetailsWork?.cancel()
        applyStatus(store.status, forceHeader: true, allowMenuResize: true)
        store.refresh()
    }

    func menuDidClose(_ menu: NSMenu) {
        store.isOwnMenuOpen = false
        deferredDetailsWork?.cancel()
        headerView.resetTrackingState()
    }

    private func applyDetails(_ status: CellularStatus) {
        let showDetails = status.isConnected && !status.ip4.isEmpty
        detailsItem.isHidden = !showDetails
        if showDetails {
            detailsView.update(status: status)
        }
    }

    private func applyStatus(_ status: CellularStatus, forceHeader: Bool = false, allowMenuResize: Bool = false) {
        if let button = statusItem?.button {
            button.image = menuBarSymbolImage(named: status.symbolName)
        }
        headerView.update(status: status, force: forceHeader)
        statusView.update(status: status)

        let showDetails = status.isConnected && !status.ip4.isEmpty
        let needsResize = (detailsItem.isHidden == showDetails)
        if !allowMenuResize && store.isOwnMenuOpen && needsResize && headerView.isAnimatingUserToggle {
            // Let NSSwitch finish its native Liquid Glass slide animation before resizing the open NSMenu.
            deferredDetailsWork?.cancel()
            let work = DispatchWorkItem { [weak self] in
                guard let self else { return }
                self.applyDetails(self.store.status)
            }
            deferredDetailsWork = work
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.36, execute: work)
        } else {
            deferredDetailsWork?.cancel()
            applyDetails(status)
        }
    }

    @objc private func openCellularSettings() {
        NSApp.activate(ignoringOtherApps: true)
        store.refresh()
        if let win = settingsWindow {
            store.settingsReloadNonce &+= 1
            win.makeKeyAndOrderFront(nil)
            return
        }
        let root = SettingsView(store: store, onClose: { [weak self] in
            self?.settingsWindow?.close()
        })
        let host = NSHostingController(rootView: root)
        let win = NSWindow(contentViewController: host)
        win.title = L("Cellular Settings")
        win.styleMask = [.titled, .closable]
        win.isReleasedWhenClosed = false
        win.delegate = self
        win.layoutIfNeeded()
        win.center()
        win.setFrameAutosaveName("CellularSettingsWindow")
        win.makeKeyAndOrderFront(nil)
        settingsWindow = win
    }

    @objc private func openNetworkSettings() {
        if let url = URL(string: "x-apple.systempreferences:com.apple.Network-Settings.extension") {
            NSWorkspace.shared.open(url)
        }
    }

    func windowWillClose(_ notification: Notification) {
        if (notification.object as? NSWindow) === settingsWindow {
            settingsWindow = nil
        }
    }
}

@main
final class CellularControlMain {
    private static let appDelegate = AppDelegate()

    static func main() {
        let app = NSApplication.shared
        app.delegate = appDelegate
        app.run()
    }
}
