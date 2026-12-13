import SwiftUI
import WidgetKit

@main
struct VoiceBridgeWidgetBundle: WidgetBundle {
    var body: some Widget {
        DictationLiveActivity()
        DictationControlWidget()
    }
}
