// The whole screen against the real bridge (bridge_service.py: the bridge's own Status, Pairing
// and Control interfaces and its HTTP pairing endpoint on a private bus and loopback). Every Back,
// OK on each kind of card, pairing a client with the code the screen shows, checking for and
// starting an update through the question, the speaker held off for video, and closing.
import QtQuick
import QtTest
import org.kde.plasma.workspace.dbus as DBus
import ".."
import "../../components"

KeysCase {
    name: "BridgeFlow"

    function init() {
        openScreen()
        tryCompare(win, "link", "live", 10000)
        verify(card().activeFocus, "the first card has the focus")
    }

    function setPlaying(playing) {
        let done = false
        DBus.SessionBus.asyncCall({service: "org.bigscreen.Bridge", path: "/org/bigscreen/Test",
                                   iface: "org.bigscreen.Test", member: "SetPlaying", arguments: [playing]},
                                  () => done = true, () => done = true)
        tryVerify(() => done, 3000, "SetPlaying did not answer")
        tryVerify(() => (Ui.playingName() !== "") === playing, 3000, "the screen did not see playback change")
    }

    function backs() {
        return [() => press(Qt.Key_Escape), () => press(Qt.Key_Back), () => press(Qt.Key_Backspace),
                () => mouseClick(win.contentItem, 20, 20, Qt.BackButton)]
    }

    function test_a_the_bridges_data_and_every_back() {
        compare(Ui.snap.name, "Living Room TV")
        compare(Ui.snap.active_app, "stremio")
        compare(cards.count, 11)
        const spy = createTemporaryObject(spyComponent, win.contentItem, {target: win})
        for (const back of backs()) {
            press(Qt.Key_Return)
            verify(card().expanded, "OK shows the data sources")
            back()
            verify(!card().expanded, "Back folds them")
        }
        press(Qt.Key_Down, 3)
        compare(cards.currentIndex, 3)
        verify(card().activeFocus)
        compare(spy.count, 0)
    }

    function test_b_pairing_a_client_with_the_code_on_screen() {
        press(Qt.Key_Down, 2)
        tryVerify(() => Ui.pairing && Ui.pairing.reason === "unpaired", 5000, "no code while unpaired")
        const first = Ui.pairing.code
        press(Qt.Key_Return)
        tryVerify(() => Ui.pairing && Ui.pairing.reason === "requested" && Ui.pairing.code !== first, 5000,
                  "OK did not ask the bridge for a new code")
        verify(!card().expanded)
        const xhr = new XMLHttpRequest()
        let answered = false
        xhr.onreadystatechange = () => { if (xhr.readyState === XMLHttpRequest.DONE) answered = true }
        xhr.open("POST", "http://127.0.0.1:" + port() + "/pair")
        xhr.setRequestHeader("Content-Type", "application/json")
        xhr.send(JSON.stringify({code: Ui.pairing.code, name: "Home Assistant"}))
        tryVerify(() => answered, 5000, "no answer from /pair")
        compare(xhr.status, 200, xhr.responseText)
        tryVerify(() => Ui.pairing === null, 5000, "the used code stayed on screen")
    }

    function test_c_checking_and_updating_through_the_question() {
        setPlaying(false)
        press(Qt.Key_Down)
        compare(card().objectName, "updateCard")
        tryVerify(() => card().actions.length > 0, 5000)
        if (card().actions[0].id === "check") {
            press(Qt.Key_Return)   // update_check against the bridge's release list
            tryCompare(card(), "message", "99.0.0 is available.", 5000)
        }
        tryVerify(() => card().actions.map(a => a.id).join() === "install,check", 5000)
        setPlaying(true)
        const spy = createTemporaryObject(spyComponent, win.contentItem, {target: win})
        for (const back of backs()) {
            press(Qt.Key_Return)
            verify(card().confirming, "Update now asks while something plays")
            back()
            verify(!card().confirming, "Back answers Cancel")
            compare(card().message, "Not updated; playback goes on.")
        }
        compare(spy.count, 0, "Back while asking closed the screen")
        compare(calls("systemctl start --no-block bigscreen-bridge-update.service"), 0, "Cancel started the updater")
        press(Qt.Key_Return)
        press(Qt.Key_Right)
        press(Qt.Key_Return)   // Update anyway: the bridge starts its updater
        tryVerify(() => calls("systemctl start --no-block bigscreen-bridge-update.service") === 1, 5000,
                  "the updater was not started")
        tryVerify(() => card().message.indexOf("Updating to 99.0.0") === 0, 5000, card().message)
        setPlaying(false)
    }

    function test_d_back_on_a_folded_card_closes_the_screen() {
        const spy = createTemporaryObject(spyComponent, win.contentItem, {target: win})
        mouseClick(win.contentItem, 20, 20, Qt.BackButton)
        compare(spy.count, 1)
    }

    function test_e_the_speaker_held_for_video_is_a_normal_state() {
        compare(Ui.snap.speaker_hold.held, true)
        compare(Ui.snap.speaker_hold.reason, "stremio")
        compare(Ui.snap.sendspin.status, "held")
        compare(Ui.snap.sendspin.hold_reason, "stremio")
        press(Qt.Key_Down, 3)
        compare(card().appId, "couchside")
        compare(findChild(card(), "appDetail").text, "Off while a video app is in front")
        compare(Ui.diag.sendspin.status, "held")
    }

    function port() {
        const xhr = new XMLHttpRequest()
        xhr.open("GET", "file://" + callsFile + ".ready", false)
        xhr.send()
        return xhr.responseText.trim()
    }

    Component {
        id: spyComponent
        SignalSpy { signalName: "closeRequested" }
    }
}
