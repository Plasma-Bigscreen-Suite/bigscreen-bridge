// Update: the bridge's own updater (bigscreen-bridge-update.service), by hand.
// ◀ ▶ choose between "Update now" and "Check now", OK runs it. While something plays,
// "Update now" asks first: Cancel (chosen) or Update anyway; Back also cancels.
// Fixtures are read-only: there OK shows the data sources.
import QtQuick
import QtQuick.Layouts
import QtQuick.Controls as QQC2
import org.kde.kirigami as Kirigami
import org.kde.bigscreen.ui as BigscreenUI

Card {
    id: root
    objectName: "updateCard"
    // The snapshot's `update` object; null from a bridge that does not report updates.
    readonly property var u: Ui.snap.update || null
    readonly property bool live: Ui.execute !== null
    readonly property bool running: !!u && u.running === true
    readonly property var last: u ? u.last_result : null
    readonly property bool lastFailed: !!last && last.outcome !== "updated"
    property bool confirming: false
    property string playingName: ""
    property int choice: 0
    property bool sending: false
    property string message: ""
    property bool messageBad: false

    // What OK can do now, in order on screen.
    readonly property var actions: {
        if (!live || !u || sending) return []
        if (confirming) return [{id: "cancel", label: "Cancel"}, {id: "anyway", label: "Update anyway"}]
        const found = []
        if ((u.available === true && !running) || u.phase === "waiting")
            found.push({id: "install", label: "Update now"})
        if (!running)
            found.push({id: "check", label: "Check now"})
        return found
    }
    onActionsChanged: choice = Math.max(0, Math.min(choice, actions.length - 1))
    // Leaving the card or a state change while asking: the question no longer stands.
    onActiveFocusChanged: if (!activeFocus) confirming = false
    onRunningChanged: if (running) confirming = false

    heading: "Update"
    headingDetail: u ? "bigscreen-bridge-update.service · " + u.channel + " releases · nightly "
                       + (u.auto ? "on" : "off") : "bigscreen-bridge-update.service"
    sources: "<b>Snapshot:</b> update.installed, latest, available, checked_at, check_error, running, phase, "
           + "target, last_result, channel, auto<br><b>Commands:</b> update_check, update_install "
           + "(even_if_playing) on org.bigscreen.Bridge.Control"
    activate: actions.length ? function() { root.run(root.actions[root.choice].id) } : null
    // Back while asking answers "Cancel"; nearer the focus than the page's handler, so the
    // screen stays open. Backspace, which the library leaves alone, does the same below.
    BigscreenUI.BackHandler.enabled: confirming
    BigscreenUI.BackHandler.onActivated: run("cancel")
    keyHandler: function(event) {
        if (confirming && event.key === Qt.Key_Backspace) {
            run("cancel")
            return true
        }
        if (actions.length > 1 && event.key === Qt.Key_Left) {
            choice = Math.max(0, choice - 1)
            return true
        }
        if (actions.length > 1 && event.key === Qt.Key_Right) {
            choice = Math.min(actions.length - 1, choice + 1)
            return true
        }
        return false
    }

    function say(text, bad) {
        message = text
        messageBad = !!bad
    }

    function send(request, onOk) {
        sending = true
        say(request.command === "update_check" ? "Checking…" : "Starting the update…", false)
        Ui.execute(request, reply => {
            sending = false
            if (reply.ok) {
                onOk(reply.result || {})
            } else if (reply.error && reply.error.code === "busy" && /even_if_playing/.test(reply.error.message)) {
                // Something started playing since the screen last looked: ask after all.
                playingName = Ui.playingName() || "Something"
                confirming = true
                choice = 0
                say("", false)
            } else {
                say((request.command === "update_check" ? "Check failed: " : "Update not started: ")
                    + ((reply.error && reply.error.message) || "no answer"), true)
            }
        })
    }

    function run(id) {
        if (id === "cancel") {
            confirming = false
            choice = 0
            say("Not updated; playback goes on.", false)
        } else if (id === "check") {
            send({command: "update_check"}, result => say(
                result.available === true ? result.latest + " is available."
                : result.available === false ? "Checked: up to date." : "Checked.", false))
        } else if (id === "install" && Ui.playingName() !== "") {
            playingName = Ui.playingName()
            confirming = true
            choice = 0
            say("", false)
        } else {
            const anyway = id === "anyway"
            confirming = false
            send(anyway ? {command: "update_install", even_if_playing: true} : {command: "update_install"},
                 result => say("Updating to " + (result.version || "the newest release")
                               + ". The bridge restarts and this screen reconnects.", false))
        }
    }

    // The words for the current state; never a bare "unknown".
    readonly property string headline: {
        if (!u) return "Unknown"
        if (confirming) return playingName + " is playing"
        if (running) return "Updating…"
        if (u.available === true) return u.latest + " available"
        if (u.available === false) return "Up to date (" + u.installed + ")"
        return "Not checked yet"
    }
    readonly property string explanation: {
        if (!u)
            return "This bridge does not report updates. Update it at a shell: bigscreen-bridge-update --now"
        if (confirming)
            return "Updating restarts the bridge and stops " + playingName
                 + " for about a minute. Update anyway?"
        if (running) {
            switch (u.phase) {
            case "checking": return "Checking for a newer release."
            case "waiting": return "Waiting for playback to stop" + (u.target ? " to install " + u.target : "")
                                   + ". Update now installs at once."
            case "installing": return "Installing " + (u.target || "the newest release")
                                      + ". The bridge restarts and this screen reconnects."
            default: return "Starting the updater."
            }
        }
        if (u.available === true) return "Installed: " + u.installed + ". Update now installs " + u.latest + "."
        if (u.available === false) return "Installed: " + u.installed + ", the newest " + u.channel + " release."
        return u.check_error ? "Installed: " + u.installed + ". The last check did not reach GitHub."
                             : "Installed: " + u.installed + ". Check now asks GitHub for the newest release."
    }
    // On the focused card's highlight the state colours are hard to read: plain text there.
    readonly property color tone: activeFocus ? Kirigami.Theme.textColor : !u ? Kirigami.Theme.disabledTextColor
        : confirming ? Kirigami.Theme.neutralTextColor
        : running ? Kirigami.Theme.highlightColor
        : u.available === true ? Kirigami.Theme.neutralTextColor
        : u.available === false ? Kirigami.Theme.positiveTextColor : Kirigami.Theme.disabledTextColor

    RowLayout {
        Layout.fillWidth: true
        spacing: Ui.pad

        Kirigami.Icon {
            Layout.alignment: Qt.AlignTop
            source: root.confirming ? "dialog-warning" : root.running ? "view-refresh"
                  : root.u && root.u.available === true ? "update-none" : "dialog-ok"
            implicitWidth: Math.round(56 * Ui.scale)
            implicitHeight: implicitWidth
            color: root.tone
            isMask: true
        }

        ColumnLayout {
            Layout.fillWidth: true
            spacing: Math.round(6 * Ui.scale)
            QQC2.Label {
                objectName: "updateHeadline"
                Layout.fillWidth: true
                wrapMode: Text.Wrap
                text: root.headline
                font.pixelSize: Ui.heading
                font.weight: Font.DemiBold
                color: root.tone
            }
            QQC2.Label {
                Layout.fillWidth: true
                wrapMode: Text.Wrap
                text: root.explanation
                font.pixelSize: Ui.body
            }
            QQC2.Label {
                objectName: "updateLast"
                Layout.fillWidth: true
                visible: text !== "" && !root.confirming
                wrapMode: Text.Wrap
                text: !root.u ? ""
                    : root.last ? (root.last.outcome === "updated"
                                   ? "Last update: " + (root.last.message || "updated") + ", " + Ui.ago(root.last.at)
                                   : "Last update failed, " + Ui.ago(root.last.at) + ": " + (root.last.message || root.last.outcome))
                    : ""
                font.pixelSize: Ui.small
                color: root.activeFocus ? Kirigami.Theme.textColor
                     : root.lastFailed ? Kirigami.Theme.negativeTextColor : Kirigami.Theme.disabledTextColor
                font.weight: root.lastFailed ? Font.DemiBold : Font.Normal
            }
            QQC2.Label {
                objectName: "updateChecked"
                Layout.fillWidth: true
                visible: !!root.u && !root.confirming
                wrapMode: Text.Wrap
                text: !root.u ? "" : root.u.check_error
                    ? "Last check failed, " + Ui.ago(root.u.checked_at) + ": " + root.u.check_error
                    : root.u.checked_at ? "Checked " + Ui.ago(root.u.checked_at) + (root.u.latest ? " · newest: " + root.u.latest : "")
                    : "Never checked; the bridge checks every 6 hours and the updater every night."
                font.pixelSize: Ui.small
                color: root.activeFocus ? Kirigami.Theme.textColor
                     : root.u && root.u.check_error ? Kirigami.Theme.negativeTextColor : Kirigami.Theme.disabledTextColor
            }
        }
    }

    // The actions: ◀ ▶ choose, OK runs the chosen one. Room around them for the focus outline.
    Flow {
        objectName: "updateActions"
        Layout.fillWidth: true
        Layout.topMargin: Ui.focusWidth * 2
        Layout.leftMargin: Ui.focusWidth * 2
        visible: root.actions.length > 0
        spacing: Ui.pad
        Repeater {
            model: root.actions
            Rectangle {
                required property var modelData
                required property int index
                readonly property bool chosen: root.activeFocus && index === root.choice
                objectName: "updateAction_" + modelData.id
                implicitWidth: Math.max(Math.round(240 * Ui.scale), label.implicitWidth + Math.round(64 * Ui.scale))
                implicitHeight: Math.round(72 * Ui.scale)
                radius: height / 2
                color: chosen ? Qt.darker(Kirigami.Theme.highlightColor, 1.6)
                              : Qt.rgba(Kirigami.Theme.textColor.r, Kirigami.Theme.textColor.g, Kirigami.Theme.textColor.b, 0.1)
                border.width: chosen ? Math.round(4 * Ui.scale) : 0
                border.color: "white"
                scale: chosen ? 1.03 : 1
                QQC2.Label {
                    id: label
                    anchors.centerIn: parent
                    text: modelData.label
                    font.pixelSize: Ui.body
                    font.weight: parent.chosen ? Font.Bold : Font.Normal
                    color: parent.chosen ? "white" : Kirigami.Theme.textColor
                }
            }
        }
    }

    QQC2.Label {
        objectName: "updateMessage"
        Layout.fillWidth: true
        visible: text !== ""
        wrapMode: Text.Wrap
        text: root.message
        font.pixelSize: Ui.body
        color: root.messageBad && !root.activeFocus ? Kirigami.Theme.negativeTextColor : Kirigami.Theme.textColor
        font.weight: root.messageBad ? Font.DemiBold : Font.Normal
    }

    QQC2.Label {
        Layout.fillWidth: true
        wrapMode: Text.Wrap
        text: !root.live ? "Read-only fixture: OK shows the data sources"
            : root.actions.length > 1 ? "◀ ▶ choose · OK " + root.actions[root.choice].label.toLowerCase()
                                        + (root.confirming ? " · Back: do not update" : "")
            : root.actions.length === 1 ? "OK " + root.actions[0].label.toLowerCase()
            : root.sending ? "Waiting for the bridge…" : "OK shows the data sources"
        font.pixelSize: Ui.small
        color: Kirigami.Theme.disabledTextColor
    }
}
