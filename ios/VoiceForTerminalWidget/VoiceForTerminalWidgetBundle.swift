import SwiftUI
import WidgetKit

@main
struct VoiceForTerminalWidgetBundle: WidgetBundle {
    var body: some Widget {
        DictationLiveActivity()
        DictationControlWidget()
        DictationLockScreenWidget()
    }
}
