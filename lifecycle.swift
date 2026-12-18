import AppKit
import Foundation

// Only the exact installed application can receive a normal termination request.
let arguments = CommandLine.arguments
guard arguments.count == 4 else { exit(64) }
let target = URL(fileURLWithPath: arguments[2]).resolvingSymlinksInPath().standardizedFileURL
let identifier = arguments[3]
func matches() -> [NSRunningApplication] {
    NSRunningApplication.runningApplications(withBundleIdentifier: identifier).filter {
        !$0.isTerminated && $0.bundleURL?.resolvingSymlinksInPath().standardizedFileURL.path == target.path
    }
}
func waitFor(_ test: () -> Bool) -> Bool {
    let limit = Date().addingTimeInterval(15)
    while Date() < limit {
        if test() { return true }
        RunLoop.current.run(until: Date().addingTimeInterval(0.15))
    }
    return test()
}
func fail(_ message: String) -> Never {
    FileHandle.standardError.write(Data((message + "\n").utf8))
    exit(1)
}
switch arguments[1] {
case "stop":
    let apps = matches()
    guard apps.count <= 1 else { fail("有多个同路径实例，暂缓安装") }
    for app in apps {
        guard app.terminate() else { fail("Nexus 拒绝退出，请检查是否有未完成的操作") }
    }
    guard waitFor({ matches().isEmpty }) else { fail("Nexus 未退出，未强制结束") }
    print(apps.isEmpty ? "idle" : "running")
case "start":
    if matches().isEmpty {
        let config = NSWorkspace.OpenConfiguration()
        config.activates = false
        config.createsNewApplicationInstance = true
        NSWorkspace.shared.openApplication(at: target, configuration: config) { _, error in
            if let error = error { fail(error.localizedDescription) }
        }
    }
    guard waitFor({ matches().contains(where: { $0.isFinishedLaunching }) }) else {
        fail("未检测到指定路径的 Nexus 启动完成")
    }
    RunLoop.current.run(until: Date().addingTimeInterval(1.5))
    guard let app = matches().first(where: { $0.isFinishedLaunching }) else {
        fail("Nexus 启动后退出")
    }
    print(app.processIdentifier)
case "check":
    guard let app = matches().first(where: { $0.isFinishedLaunching }) else {
        fail("没有已运行的指定实例")
    }
    print(app.processIdentifier)
default:
    exit(64)
}
