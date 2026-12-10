// Bridge status: a 10-foot status screen for Plasma Bigscreen; it writes only a new pairing code
// and, on the Update card, "Check now" and "Update now".
// Live (default): reads org.bigscreen.Bridge.Status on the session bus.
// Fixtures:       `-- --fixtures [scenario[:card[:sources]]]` reads fixtures/*.json instead.
// Remote: ▲ ▼ move · OK show data sources · Back close · ◀ ▶ scenario (fixtures only).
//
// This file needs no KDE Bigscreen UI. The page is in App.qml, which needs it
// (org.kde.bigscreen.ui); when that cannot be loaded, the window says so instead.
//
// After the arguments above:
//   --shot FILE      draw the window to FILE and quit
//   --self-test      quit at once: status 0 if the page loads, 1 if it does not
import QtQuick
import QtQuick.Layouts
import QtQuick.Window
import QtQuick.Controls as QQC2
import org.kde.kirigami as Kirigami
import "components"

QQC2.ApplicationWindow {
    id: window
    title: "Bridge status"
    visible: true
    visibility: shot || selfTest ? Window.Windowed : Window.FullScreen
    width: 1920
    height: 1080
    color: Kirigami.Theme.backgroundColor

    // Everything after `--` on the qml6 command line is ours; decided before anything loads.
    // Settable only so the key tests can open the screen in a chosen mode.
    property var ourArgs: {
        const args = Qt.application.arguments
        return args.indexOf("--") >= 0 ? args.slice(args.indexOf("--") + 1) : []
    }
    readonly property bool live: ourArgs[0] !== "--fixtures"
    readonly property string shot: ourArgs.indexOf("--shot") >= 0 ? ourArgs[ourArgs.indexOf("--shot") + 1] || "" : ""
    readonly property bool selfTest: ourArgs.indexOf("--self-test") >= 0
    property var scenarios: []
    property int current: 0
    property real loadedAt: Date.now()
    property real generatedMs: 0
    property string loadError: ""
    property int startCard: 0
    property bool startSources: false
    // Live only: "connecting" until the first answer, then "live" or "unreachable".
    property string link: "connecting"
    property real lastReadMs: 0
    // Behind another app nothing here is seen: the clock stops and the bridge is not
    // read. Coming back redraws at once with a fresh read (KWin reports the switch
    // through the application state: Active in front, Inactive behind another window).
    readonly property bool foreground: Qt.application.state === Qt.ApplicationActive
    signal closeRequested()   // Back on a folded card, just before the screen quits
    onForegroundChanged: {
        console.info("Bridge status", foreground ? "in front: resuming" : "in the background: paused")
        if (foreground) tick()
    }

    function tick() {
        Ui.nowMs = window.generatedMs + (Date.now() - window.loadedAt)
        Ui.wallMs = Date.now()
    }

    // Started from a systemd unit, the window has no activation token; ask KWin for focus
    // so the remote's keys reach this window rather than the app underneath.
    onVisibleChanged: if (visible) requestActivate()

    readonly property var allSections: [
        {file: "OverviewSection.qml"},
        {file: "UpdateSection.qml"},
        {file: "PairingSection.qml"},
        {file: "AppSection.qml", app: "couchside"},
        {file: "AppSection.qml", app: "stremio"},
        {file: "AppSection.qml", app: "flimmer"},
        {file: "AppSection.qml", app: "vacuumtube"},
        {file: "LightsSection.qml"},
        {file: "MprisSection.qml"},
        {file: "CommandsSection.qml"},
        {file: "WarningsSection.qml"}
    ]
    // Without a bridge there is nothing current to show beyond the Bridge card.
    readonly property var sections: Ui.offline ? allSections.slice(0, 1) : allSections

    Binding { target: Ui; property: "scale"; value: Math.max(0.6, window.height / 1080) }
    Binding { target: Ui; property: "offline"; value: window.live && window.link !== "live" }
    Binding { target: Ui; property: "link"; value: window.live ? window.link : "fixture" }

    function show(data) {
        generatedMs = Date.parse((data.diagnostics || {}).generated_at) || Date.now()
        loadedAt = Date.now()
        Ui.nowMs = generatedMs
        Ui.fixture = data
    }

    // Fixture mode only. Local files need QML_XHR_ALLOW_FILE_READ=1; the launch script sets it.
    function readJson(name) {
        const xhr = new XMLHttpRequest()
        xhr.open("GET", Qt.resolvedUrl("fixtures/" + name), false)
        xhr.send()
        if (!xhr.responseText)
            throw new Error("cannot read fixtures/" + name + " (is QML_XHR_ALLOW_FILE_READ=1 set?)")
        return JSON.parse(xhr.responseText)
    }

    function load(i) {
        if (live || !scenarios.length) return
        current = (i + scenarios.length) % scenarios.length
        try {
            show(readJson(scenarios[current].file))
            loadError = ""
        } catch (e) {
            loadError = String(e)
        }
    }

    Component.onCompleted: {
        const ours = ourArgs.filter((arg, i) => arg !== "--self-test" && arg !== "--shot" && ourArgs[i - 1] !== "--shot")
        const view = String((live ? ours[0] : ours[1]) || "").split(":")
        if (live) view.unshift("")
        startCard = Math.max(0, Math.min(allSections.length - 1, parseInt(view[1]) || 0))
        startSources = view[2] === "sources"
        if (live) return
        try {
            scenarios = readJson("index.json")
            load(Math.max(0, scenarios.findIndex(s => s.id === view[0])))
        } catch (e) {
            loadError = String(e)
        }
    }

    Loader {
        objectName: "liveSource"
        // Nothing to show the answers on without the page.
        active: window.live && !window.selfTest && pages.status === Loader.Ready
        source: "components/LiveSource.qml"
        onLoaded: {
            item.paused = Qt.binding(() => !window.foreground)
            item.loaded.connect(status => {
                window.link = "live"
                Ui.linkError = ""
                window.lastReadMs = Date.now()
                window.loadError = ""
                window.show(Object.assign({}, status.snapshot,
                                          {diagnostics: status.diagnostics, pairing: status.pairing}))
            })
            Ui.startPairing = () => item.startPairing()
            Ui.execute = (request, done) => item.execute(request, done)
            item.failed.connect(reason => {
                // Never leave the last answer on screen as if it were current.
                window.link = "unreachable"
                window.loadError = reason
                Ui.linkError = reason
                Ui.fixture = ({})
            })
        }
    }

    Timer {
        // Ages and the pairing countdown; only while someone can see them.
        interval: 500
        running: window.foreground
        repeat: true
        onTriggered: window.tick()
    }

    // What stops the page from loading, "" when nothing does. The cards load one by one later and
    // draw with the library, so Card.qml is compiled here too: a library that is missing, or that
    // lacks its types, then shows the message below rather than empty cards.
    readonly property string problem: ["App.qml", "components/Card.qml"]
        .map(file => Qt.createComponent(file)).filter(component => component.status === Component.Error)
        .map(component => component.errorString().trim().replace(/\s*\n\s*/g, "; ")).join("; ")

    // The window's own colour as an item too, holding the page or the message, so that --shot
    // pictures have it (the window's content item cannot be grabbed from QML).
    Rectangle {
        id: screen
        anchors.fill: parent
        color: Kirigami.Theme.backgroundColor

        Loader {
            id: pages
            objectName: "page"
            anchors.fill: parent
            focus: true
            active: window.problem === ""
            Component.onCompleted: {
                if (window.problem)
                    console.error("Bridge Status cannot open: KDE Bigscreen UI (org.kde.bigscreen.ui) is missing or does not fit. The bridge itself keeps working. Run: bigscreen-suite doctor.", window.problem)
                setSource("App.qml", {shell: window})
            }
        }

        // Shown instead of the page when it cannot be loaded: the screen's own type and colours.
        FocusScope {
            objectName: "missingModule"
            anchors.fill: parent
            visible: window.problem !== "" || pages.status === Loader.Error
            focus: visible
            onVisibleChanged: if (visible) forceActiveFocus()
            Keys.onPressed: event => {
                if ([Qt.Key_Return, Qt.Key_Enter, Qt.Key_Select, Qt.Key_Space,
                     Qt.Key_Escape, Qt.Key_Back, Qt.Key_Backspace].includes(event.key)) {
                    event.accepted = true
                    window.close()
                }
            }

            ColumnLayout {
                anchors.fill: parent
                anchors.leftMargin: Ui.pad * 2.5
                anchors.rightMargin: Ui.pad * 2.5
                anchors.topMargin: Ui.pad * 1.5
                anchors.bottomMargin: Ui.pad
                spacing: Ui.gap

                QQC2.Label {
                    text: "Bridge Status cannot open"
                    font.pixelSize: Ui.title
                    font.weight: Font.Bold
                }
                QQC2.Label {
                    Layout.fillWidth: true
                    wrapMode: Text.Wrap
                    text: "It needs KDE Bigscreen UI (org.kde.bigscreen.ui), which is not installed or does not fit "
                        + "this version of Qt. The bridge itself keeps working: Home Assistant, the apps and the "
                        + "remote are not affected."
                    font.pixelSize: Ui.body
                }
                QQC2.Label {
                    Layout.fillWidth: true
                    Layout.topMargin: Ui.gap
                    wrapMode: Text.Wrap
                    text: "To see what to install, run this in a terminal on this computer:"
                    font.pixelSize: Ui.body
                    color: Kirigami.Theme.disabledTextColor
                }
                QQC2.Label {
                    text: "bigscreen-suite doctor"
                    font.pixelSize: Ui.heading
                    font.family: "monospace"
                }
                Item { Layout.fillHeight: true }
                QQC2.Label {
                    text: "OK  Close    Back  Close"
                    font.pixelSize: Ui.small
                    color: Kirigami.Theme.disabledTextColor
                }
            }
        }
    }

    Timer {
        interval: 0
        running: window.selfTest
        onTriggered: Qt.exit(pages.status === Loader.Ready ? 0 : 1)
    }
    Timer {
        // Fixture data and a settled list before the picture.
        interval: 2500
        running: window.shot !== ""
        onTriggered: screen.grabToImage(result => {
            result.saveToFile(window.shot)
            Qt.quit()
        })
    }
}
