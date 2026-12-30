import Foundation
import Darwin

func L(_ key: String) -> String {
    NSLocalizedString(key, comment: "")
}

struct CellularStatus: Codable, Equatable {
    var state: String = "booting"
    var enabled: Bool = false
    var service_active: Bool = true
    var sim_ready: Bool = false
    var registered: Bool = false
    var roaming: Bool = false
    var allow_roaming: Bool = false
    var carrier: String = ""
    var mcc: UInt32 = 0
    var mnc: UInt32 = 0
    var rat: String = ""
    var apn: String = ""
    var configured_apn: String = ""
    var username: String = ""
    var auth_type: UInt32 = 0
    var ip_family: UInt32 = 3
    var interface: String = "pdp_ip0"
    var cid: Int = -1
    var ip4: String = ""
    var ip6: String = ""
    var dns1: String = ""
    var dns2: String = ""
    var mtu: UInt32 = 1400
    var rx_bytes: UInt64 = 0
    var tx_bytes: UInt64 = 0
    var rx_pkts: UInt64 = 0
    var tx_pkts: UInt64 = 0
    var last_error: String = ""

    var isOn: Bool { enabled && service_active }
    var isConnected: Bool { isOn && state == "connected" }

    var localizedCarrier: String {
        guard !carrier.isEmpty else { return L("Cellular") }
        let translated = L(carrier)
        return translated.isEmpty ? carrier : translated
    }

    var stateLabel: String {
        if !enabled { return L("Off") }
        if !service_active { return L("Service Inactive") }
        switch state {
        case "connected":       return L("Connected")
        case "connecting":      return L("Connecting…")
        case "searching":       return L("Searching…")
        case "registered":      return L("Connecting…")
        case "suspended":       return L("Suspended")
        case "no_sim":          return L("No SIM")
        case "roaming_blocked": return L("Roaming Blocked")
        case "booting":         return L("Starting…")
        case "error":           return L("Connection Error")
        default:                return L("Not Connected")
        }
    }

    var symbolName: String {
        if !isOn { return "antenna.radiowaves.left.and.right.slash" }
        switch state {
        case "no_sim", "error": return "exclamationmark.triangle"
        default: return "antenna.radiowaves.left.and.right"
        }
    }
}

enum CellularIPC {
    static let socketPath = "/var/run/j418_basebandd.sock"
    static let statePath  = "/var/run/j418_cellular_state.json"
    static let notifyName = "com.macosonipad.cellular.changed"
    static let controlKind = "com.macosonipad.CellularControl.Toggle"

    @discardableResult
    static func sendCommand(_ command: String) -> String? {
        let fd = socket(AF_UNIX, SOCK_STREAM, 0)
        guard fd >= 0 else { return nil }
        defer { close(fd) }

        var tv = timeval(tv_sec: 2, tv_usec: 0)
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, socklen_t(MemoryLayout<timeval>.size))
        setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, socklen_t(MemoryLayout<timeval>.size))

        var addr = sockaddr_un()
        addr.sun_family = sa_family_t(AF_UNIX)
        let bytes = Array(socketPath.utf8CString)
        let maxLen = MemoryLayout.size(ofValue: addr.sun_path)
        guard bytes.count <= maxLen else { return nil }
        withUnsafeMutablePointer(to: &addr.sun_path) { ptr in
            ptr.withMemoryRebound(to: CChar.self, capacity: maxLen) { dst in
                for i in 0..<bytes.count { dst[i] = bytes[i] }
            }
        }

        let rc = withUnsafePointer(to: &addr) { ptr in
            ptr.withMemoryRebound(to: sockaddr.self, capacity: 1) { sa in
                connect(fd, sa, socklen_t(MemoryLayout<sockaddr_un>.size))
            }
        }
        guard rc == 0 else { return nil }

        let payload = command + "\n"
        _ = payload.withCString { cstr in
            write(fd, cstr, strlen(cstr))
        }

        var data = Data()
        var buf = [UInt8](repeating: 0, count: 4096)
        while true {
            let n = read(fd, &buf, buf.count)
            if n <= 0 { break }
            data.append(buf, count: n)
        }
        return String(data: data, encoding: .utf8)
    }

    static func fetchStatus() -> CellularStatus {
        if let raw = sendCommand("status"),
           let data = raw.data(using: .utf8),
           let st = try? JSONDecoder().decode(CellularStatus.self, from: data) {
            return st
        }
        if let data = try? Data(contentsOf: URL(fileURLWithPath: statePath)),
           let st = try? JSONDecoder().decode(CellularStatus.self, from: data) {
            return st
        }
        return CellularStatus()
    }

    static func formatBytes(_ b: UInt64) -> String {
        let f = ByteCountFormatter()
        f.allowedUnits = [.useKB, .useMB, .useGB]
        f.countStyle = .file
        return f.string(fromByteCount: Int64(min(b, UInt64(Int64.max))))
    }
}
