// The Update card against the stand-in bridge: every state in words, every key, the question
// while something plays. Saves a picture of each state to /tmp/bigscreen-status-shots/.
import QtQuick
import QtQuick.Window
import QtTest
import org.kde.plasma.workspace.dbus as DBus
import "../components"

KeysCase {
    name: "Update"

    readonly property string shots: "/tmp/bigscreen-status-shots/"
    // Every state of update_states.json, and the words the card leads with.
    readonly property var headlines: ({
        never_checked: "Not checked yet",
        up_to_date: "Up to date (0.5.0)",
        available: "0.5.1 available",
        starting: "Updating…",
        checking: "Updating…",
        waiting: "Updating…",
        installing: "Updating…",
        updated: "Up to date (0.5.0)",
        rolled_back: "0.5.1 available",
        failed: "0.5.1 available",
        check_failed: "Not checked yet"
    })

    // A call to the stand-in's own test interface, waited for.
    function fake(member, args) {
        let done = false
        DBus.SessionBus.asyncCall({service: "org.bigscreen.Bridge", path: "/org/bigscreen/Test",
                                   iface: "org.bigscreen.Test", member: member, arguments: args},
                                  () => done = true, () => done = true)
        tryVerify(() => done, 3000, member + " did not answer")
    }

    function show(state, playing) {
        fake("SetPlaying", [!!playing])
        fake("SetUpdate", [state])
        tryVerify(() => Ui.snap.update && JSON.stringify(Ui.snap.update) !== ""
                  && card().headline === headlines[state]
                  && (Ui.playingName() !== "") === !!playing, 3000,
                  "the card never showed " + state)
    }

    function init() {
        fake("SetPlaying", [false])
        fake("SetUpdate", ["up_to_date"])
        openScreen()
        // The offscreen screen is 800 x 800; the pictures are of a 1080p television.
        win.visibility = Window.Windowed
        win.width = 1920
        win.height = 1080
        tryCompare(win, "link", "live", 5000)
        press(Qt.Key_Down)
        compare(card().objectName, "updateCard")
    }

    function labels(item, found) {
        found = found || []
        if (item.hasOwnProperty("truncated") && item.visible) found.push(item)
        for (let i = 0; i < item.children.length; i++) labels(item.children[i], found)
        return found
    }

    function save(name) {
        wait(50)   // let the scene settle (focus scale behaviours)
        grabImage(win.contentItem).save(shots + name + ".png")
    }

    function test_the_card_sits_under_the_bridge_card() {
        compare(cards.currentIndex, 1)
        compare(win.sections[1].file, "UpdateSection.qml")
    }

    function test_every_state_is_said_in_words_and_nothing_is_cut_off() {
        const names = Object.keys(headlines)
        for (let i = 0; i < names.length; i++) {
            show(names[i])
            wait(100)
            const cut = labels(card()).filter(t => t.truncated).map(t => t.text)
            compare(cut.length, 0, names[i] + ": cut off: " + cut.join(" | "))
            verify(card().explanation.length > 0, names[i])
            save((i < 9 ? "0" : "") + (i + 1) + "-" + names[i])
        }
        // The last failure is in words, and so is a failed check.
        show("rolled_back")
        tryVerify(() => findChild(card(), "updateLast").text.indexOf("did not become healthy") > 0)
        show("check_failed")
        tryVerify(() => findChild(card(), "updateChecked").text.indexOf("GitHub unreachable") > 0)
    }

    function test_available_offers_update_now_then_check_now() {
        show("available")
        compare(card().actions.map(a => a.id), ["install", "check"])
        compare(card().choice, 0)
        press(Qt.Key_Right)
        compare(card().choice, 1)
        press(Qt.Key_Right)
        compare(card().choice, 1, "no wrap")
        press(Qt.Key_Left)
        compare(card().choice, 0)
        compare(cards.currentIndex, 1, "Left and Right stay on the card")
    }

    function test_update_now_when_nothing_plays() {
        show("available")
        const before = calls("Execute update_install")
        press(Qt.Key_Return)
        tryVerify(() => calls("Execute update_install") === before + 1, 3000, "update_install was not sent")
        compare(calls("Execute update_install even_if_playing"), 0)
        tryVerify(() => card().message.indexOf("Updating to 0.5.1") === 0, 3000, card().message)
        tryCompare(card(), "headline", "Updating…", 3000)
        save("12-update-started")
    }

    function test_check_now() {
        show("never_checked")
        compare(card().actions.map(a => a.id), ["check"])
        const before = calls("Execute update_check")
        press(Qt.Key_Return)
        tryVerify(() => calls("Execute update_check") === before + 1, 3000, "update_check was not sent")
        tryCompare(card(), "message", "0.5.1 is available.", 3000)
    }

    function test_while_playing_it_asks_first_and_cancel_is_chosen() {
        show("available", true)
        const before = calls("Execute update_install")
        press(Qt.Key_Return)
        verify(card().confirming)
        compare(card().headline, "Stremio TV is playing")
        compare(card().actions.map(a => a.id), ["cancel", "anyway"])
        compare(card().choice, 0)
        save("13-playing-asks-first")
        press(Qt.Key_Return)
        verify(!card().confirming)
        compare(calls("Execute update_install"), before, "Cancel sent nothing")
        press(Qt.Key_Return)
        press(Qt.Key_Right)
        press(Qt.Key_Return)
        tryVerify(() => calls("Execute update_install even_if_playing") === 1, 3000, "Update anyway was not sent")
        verify(!card().confirming)
    }

    function test_back_cancels_the_question_and_keeps_the_screen() {
        show("available", true)
        const spy = createTemporaryObject(spyComponent, win.contentItem, {target: win})
        press(Qt.Key_Return)
        verify(card().confirming)
        press(Qt.Key_Escape)
        verify(!card().confirming)
        compare(spy.count, 0, "Back while asking must not close the screen")
        compare(card().message, "Not updated; playback goes on.")
    }

    function test_every_back_cancels_the_question_once() {
        show("available", true)
        const spy = createTemporaryObject(spyComponent, win.contentItem, {target: win})
        const backs = [() => press(Qt.Key_Back), () => press(Qt.Key_Backspace),
                       () => mouseClick(win.contentItem, 20, 20, Qt.BackButton)]
        for (let i = 0; i < backs.length; i++) {
            press(Qt.Key_Return)
            verify(card().confirming)
            backs[i]()
            verify(!card().confirming, "Back " + i + " did not cancel")
            compare(card().message, "Not updated; playback goes on.")
            verify(!card().expanded, "Back " + i + " also folded the card")
            compare(spy.count, 0, "Back " + i + " while asking closed the screen")
        }
        compare(calls("Execute update_install"), 0, "nothing was sent")
    }

    function test_playback_that_started_unseen_turns_into_the_question() {
        show("available")
        findChild(win, "liveSource").item.paused = true   // the screen does not see the change
        fake("SetPlaying", [true])
        const before = calls("Execute update_install")
        press(Qt.Key_Return)
        tryVerify(() => card().confirming, 3000, "the bridge's refusal did not become the question")
        compare(calls("Execute update_install"), before + 1)
        compare(card().choice, 0)
    }

    function test_while_updating_ok_shows_the_sources() {
        show("installing")
        compare(card().actions.length, 0)
        press(Qt.Key_Return)
        verify(card().expanded)
    }

    function test_while_waiting_for_playback_update_now_still_asks() {
        show("waiting", true)
        compare(card().actions.map(a => a.id), ["install"])
        press(Qt.Key_Return)
        verify(card().confirming)
    }

    Component {
        id: spyComponent
        SignalSpy { signalName: "closeRequested" }
    }
}
