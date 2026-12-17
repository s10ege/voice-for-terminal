import SwiftUI
import WidgetKit

/// Control usable from the Lock Screen, Control Center, and Action Button.
/// Pressing once starts background recording; pressing again stops and uploads.
struct DictationControlWidget: ControlWidget {
    static let kind = "VoiceForTerminal.DictationControl"

    var body: some ControlWidgetConfiguration {
        StaticControlConfiguration(kind: Self.kind) {
            ControlWidgetButton(action: ToggleDictationIntent()) {
                Label("Dictate", systemImage: "mic.fill")
            }
        }
        .displayName("Dictate")
        .description("Start or stop voice dictation to your laptop.")
    }
}
