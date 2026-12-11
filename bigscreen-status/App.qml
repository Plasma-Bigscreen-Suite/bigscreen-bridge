// The Bridge status page: header, the cards and the remote hints. main.qml loads this file, so
// that the window can say what is wrong when KDE Bigscreen UI is missing instead of staying empty.
import QtQuick
import QtQuick.Layouts
import QtQuick.Controls as QQC2
import org.kde.kirigami as Kirigami
import org.kde.bigscreen.ui as BigscreenUI
import "components"

FocusScope {
    id: page

    // The window: its state, the data, the command line, closeRequested().
    required property var shell

    focus: true

    // Back first folds an open "data sources" panel, then closes the screen. Escape, Back and the
    // mouse's Back button come through the library's handler; a card that asks a question has
    // its own, nearer the focus, which answers it first. Backspace stays ours, as before.
    BigscreenUI.BackHandler.onActivated: back()

    function back() {
        const card = list.currentItem && list.currentItem.item
        if (card && card.expanded) card.expanded = false
        else { shell.closeRequested(); Qt.quit() }
    }

    Keys.onPressed: event => {
        switch (event.key) {
        case Qt.Key_Left:
            shell.load(shell.current - 1); event.accepted = true; break
        case Qt.Key_Right:
            shell.load(shell.current + 1); event.accepted = true; break
        case Qt.Key_Backspace:
            back(); event.accepted = true; break
        }
    }

    Timer {
        // Apply the starting card once the list has built its delegates.
        interval: 300
        running: true
        onTriggered: {
            shell.requestActivate()
            list.currentIndex = Math.min(shell.startCard, list.count - 1)
            list.positionViewAtIndex(list.currentIndex, ListView.Contain)
            if (shell.startSources && list.currentItem && list.currentItem.item)
                list.currentItem.item.expanded = true
        }
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.leftMargin: Ui.pad * 2.5
        anchors.rightMargin: Ui.pad * 2.5
        anchors.topMargin: Ui.pad * 1.5
        anchors.bottomMargin: Ui.pad
        spacing: Ui.gap

        // Header: title, device, and either the live link or the scenario switcher.
        RowLayout {
            Layout.fillWidth: true
            spacing: Ui.pad

            ColumnLayout {
                spacing: 0
                QQC2.Label {
                    text: "Bridge status"
                    font.pixelSize: Ui.title
                    font.weight: Font.Bold
                }
                QQC2.Label {
                    text: Ui.offline ? "bigscreen-bridge.service"
                                     : (Ui.snap.name || "") + "  ·  protocol " + (Ui.snap.protocol || "?")
                    font.pixelSize: Ui.small
                    color: Kirigami.Theme.disabledTextColor
                }
            }

            Pill {
                Layout.alignment: Qt.AlignTop
                Layout.topMargin: Ui.gap
                text: !shell.live ? "MOCK DATA" : shell.link === "live" ? "LIVE" : "NO BRIDGE"
                tone: !shell.live ? Kirigami.Theme.neutralTextColor
                    : shell.link === "live" ? Kirigami.Theme.positiveTextColor : Kirigami.Theme.negativeTextColor
            }

            Item { Layout.fillWidth: true }

            // Live: when the bridge last answered.
            ColumnLayout {
                visible: shell.live
                spacing: Math.round(6 * Ui.scale)
                QQC2.Label {
                    Layout.alignment: Qt.AlignRight
                    text: shell.link === "live" ? "Updated " + Ui.span((Ui.wallMs - shell.lastReadMs) / 1000) + " ago"
                        : shell.link === "connecting" ? "Connecting…" : "Retrying every 10 s"
                    font.pixelSize: Ui.heading
                    font.weight: Font.DemiBold
                }
                QQC2.Label {
                    Layout.alignment: Qt.AlignRight
                    text: "org.bigscreen.Bridge.Status"
                    font.pixelSize: Ui.small
                    color: Kirigami.Theme.disabledTextColor
                }
            }

            // Fixtures: the scenario switcher.
            ColumnLayout {
                visible: !shell.live
                spacing: Math.round(6 * Ui.scale)
                RowLayout {
                    Layout.alignment: Qt.AlignRight
                    spacing: Ui.gap
                    Kirigami.Icon {
                        source: "go-previous"
                        implicitWidth: Ui.heading; implicitHeight: Ui.heading
                    }
                    QQC2.Label {
                        text: shell.scenarios.length ? shell.scenarios[shell.current].title : "—"
                        font.pixelSize: Ui.heading
                        font.weight: Font.DemiBold
                    }
                    Kirigami.Icon {
                        source: "go-next"
                        implicitWidth: Ui.heading; implicitHeight: Ui.heading
                    }
                }
                RowLayout {
                    Layout.alignment: Qt.AlignRight
                    spacing: Math.round(8 * Ui.scale)
                    QQC2.Label {
                        text: (shell.current + 1) + " / " + shell.scenarios.length
                        font.pixelSize: Ui.small
                        color: Kirigami.Theme.disabledTextColor
                    }
                    Repeater {
                        model: shell.scenarios.length
                        Rectangle {
                            required property int index
                            implicitWidth: Math.round(12 * Ui.scale); implicitHeight: implicitWidth
                            radius: width / 2
                            color: index === shell.current ? Kirigami.Theme.highlightColor
                                                            : Kirigami.Theme.disabledTextColor
                            opacity: index === shell.current ? 1 : 0.5
                        }
                    }
                }
            }
        }

        QQC2.Label {
            Layout.fillWidth: true
            visible: text !== ""
            text: shell.live ? "" : shell.loadError
                || (shell.scenarios.length ? shell.scenarios[shell.current].summary : "")
            color: shell.loadError ? Kirigami.Theme.negativeTextColor : Kirigami.Theme.textColor
            font.pixelSize: Ui.body
            elide: Text.ElideRight
        }

        ListView {
            id: list
            objectName: "cards"
            Layout.fillWidth: true
            Layout.fillHeight: true
            focus: true
            clip: true
            spacing: Ui.gap * 1.25
            model: shell.sections
            keyNavigationEnabled: true
            highlightMoveDuration: Kirigami.Units.longDuration
            highlightRangeMode: ListView.ApplyRange
            preferredHighlightBegin: Ui.pad
            preferredHighlightEnd: height - Ui.pad * 2
            topMargin: Ui.focusWidth * 2
            bottomMargin: Ui.focusWidth * 2
            leftMargin: Ui.focusWidth * 2
            rightMargin: Ui.focusWidth * 2

            delegate: Loader {
                required property var modelData
                required property int index
                width: ListView.view.width - ListView.view.leftMargin - ListView.view.rightMargin
                Component.onCompleted: setSource(Qt.resolvedUrl("components/" + modelData.file),
                                                 modelData.app ? {appId: modelData.app} : {})
            }
        }

        // Remote hints.
        RowLayout {
            Layout.fillWidth: true
            spacing: Ui.pad * 1.5
            Repeater {
                model: (shell.live ? [] : [["go-previous", "go-next", "Scenario"]])
                       .concat([["go-up", "go-down", "Move"], ["", "", "OK  Data sources"], ["", "", "Back  Close"]])
                RowLayout {
                    required property var modelData
                    spacing: Math.round(6 * Ui.scale)
                    Kirigami.Icon { visible: modelData[0] !== ""; source: modelData[0]; implicitWidth: Ui.body; implicitHeight: Ui.body }
                    Kirigami.Icon { visible: modelData[1] !== ""; source: modelData[1]; implicitWidth: Ui.body; implicitHeight: Ui.body }
                    QQC2.Label { text: modelData[2]; font.pixelSize: Ui.small; color: Kirigami.Theme.disabledTextColor }
                }
            }
            Item { Layout.fillWidth: true }
            QQC2.Label {
                text: shell.live ? "Session bus, no token · only the pairing code and updates can change"
                    : "Read-only · fixture " + (shell.scenarios.length ? shell.scenarios[shell.current].file : "")
                font.pixelSize: Ui.small
                color: Kirigami.Theme.disabledTextColor
            }
        }
    }
}
