import AppIntents
import SwiftUI
import WidgetKit

/// Round widget for the row under the Lock Screen clock. It always looks the same;
/// the Live Activity shows the recording.
struct DictationLockScreenWidget: Widget {
    static let kind = "VoiceForTerminal.DictationWidget"

    var body: some WidgetConfiguration {
        StaticConfiguration(kind: Self.kind, provider: DictationWidgetProvider()) { _ in
            DictationWidgetView()
                .containerBackground(.clear, for: .widget)
        }
        .configurationDisplayName("Dictate")
        .description("Start or stop a dictation to your computer.")
        .supportedFamilies([.accessoryCircular])
    }
}

private struct DictationWidgetEntry: TimelineEntry {
    let date: Date
}

private struct DictationWidgetProvider: TimelineProvider {
    func placeholder(in context: Context) -> DictationWidgetEntry {
        DictationWidgetEntry(date: .now)
    }

    func getSnapshot(in context: Context, completion: @escaping (DictationWidgetEntry) -> Void) {
        completion(DictationWidgetEntry(date: .now))
    }

    func getTimeline(in context: Context, completion: @escaping (Timeline<DictationWidgetEntry>) -> Void) {
        completion(Timeline(entries: [DictationWidgetEntry(date: .now)], policy: .never))
    }
}

private struct DictationWidgetView: View {
    var body: some View {
        ZStack {
            // Outside the button: inside its label, it can keep part of the circle from reacting.
            AccessoryWidgetBackground()
            switch DictationWidgetTap.current {
            case .runIntent:
                Button(intent: ToggleDictationFromWidgetIntent()) { icon }
                    .buttonStyle(.plain)
            case .openApp:
                icon
            }
        }
        // iOS opens this for every tap that does not run the button, so the app records then too.
        .widgetURL(DictationWidgetTap.appURL)
    }

    private var icon: some View {
        Image(systemName: "mic.fill")
            .font(.title2)
            .widgetAccentable()
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .contentShape(Rectangle())
            .accessibilityElement(children: .ignore)
            .accessibilityLabel("Dictate")
    }
}
