import UIKit

/// Controls whether iOS Auto-Lock can turn off the screen while the app records.
@MainActor
protocol IdleTimerControlling: AnyObject {
    var isIdleTimerDisabled: Bool { get set }
}

/// Holds its own request, so a Dictation and the Offline Mic Test do not end each other's.
@MainActor
final class ApplicationIdleTimerController: IdleTimerControlling {
    private static let holders = NSHashTable<ApplicationIdleTimerController>(options: .weakMemory, capacity: 2)

    var isIdleTimerDisabled: Bool {
        get { Self.holders.contains(self) }
        set {
            if newValue {
                Self.holders.add(self)
            } else {
                Self.holders.remove(self)
            }
            UIApplication.shared.isIdleTimerDisabled = !Self.holders.allObjects.isEmpty
        }
    }
}
