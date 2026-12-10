// Live mode against a stand-in bridge: every remote key.
import QtQuick
import QtTest

KeysCase {
    name: "Live"

    function init() {
        openScreen()
        tryCompare(win, "link", "live", 5000)
    }

    function test_all_cards_are_shown() {
        compare(win.sections.length, 11)
        compare(cards.count, 11)
    }

    function test_down_and_up_move_between_cards() {
        compare(cards.currentIndex, 0)
        press(Qt.Key_Down, 3)
        compare(cards.currentIndex, 3)
        press(Qt.Key_Up)
        compare(cards.currentIndex, 2)
    }

    function test_ok_opens_the_data_sources() {
        verify(!card().expanded)
        press(Qt.Key_Return)
        verify(card().expanded)
        press(Qt.Key_Return)
        verify(!card().expanded)
    }

    function test_ok_on_pairing_asks_the_bridge_for_a_new_code() {
        press(Qt.Key_Down, 2)
        compare(cards.currentIndex, 2)
        const before = calls("StartPairing")
        press(Qt.Key_Return)
        tryVerify(() => calls("StartPairing") === before + 1, 3000, "StartPairing was not called")
        verify(!card().expanded, "Pairing runs its action instead of showing sources")
    }

    function test_left_and_right_do_nothing_live() {
        press(Qt.Key_Right)
        press(Qt.Key_Left)
        compare(win.current, 0)
        compare(win.link, "live")
    }

    function test_back_folds_open_sources_first() {
        const spy = createTemporaryObject(spyComponent, win.contentItem, {target: win})
        press(Qt.Key_Return)
        verify(card().expanded)
        press(Qt.Key_Escape)
        verify(!card().expanded)
        compare(spy.count, 0, "Back with sources open must not close the screen")
    }

    function test_the_first_card_has_the_focus() {
        compare(cards.currentIndex, 0)
        verify(card().activeFocus, "the remote's keys must reach the first card")
    }

    function test_return_enter_and_select_each_act_once() {
        for (const key of [Qt.Key_Return, Qt.Key_Enter, Qt.Key_Select]) {
            verify(!card().expanded)
            press(key)
            verify(card().expanded, "opened by " + key)
            press(key)
            verify(!card().expanded, "closed by " + key)
        }
        press(Qt.Key_Space)
        verify(!card().expanded, "Space is not OK here, as before")
    }

    function test_every_back_folds_open_sources_once() {
        const spy = createTemporaryObject(spyComponent, win.contentItem, {target: win})
        const backs = [() => press(Qt.Key_Escape), () => press(Qt.Key_Back), () => press(Qt.Key_Backspace),
                       () => mouseClick(win.contentItem, 20, 20, Qt.BackButton)]
        for (let i = 0; i < backs.length; i++) {
            press(Qt.Key_Return)
            verify(card().expanded)
            backs[i]()
            verify(!card().expanded, "Back " + i + " did not fold the sources")
            compare(spy.count, 0, "Back " + i + " with sources open closed the screen")
        }
    }

    function test_a_mouse_back_press_alone_does_nothing() {
        // The library acts when the mouse's Back button is let go.
        press(Qt.Key_Return)
        mousePress(win.contentItem, 20, 20, Qt.BackButton)
        verify(card().expanded)
        mouseRelease(win.contentItem, 20, 20, Qt.BackButton)
        verify(!card().expanded)
    }

    function test_behind_another_app_it_stops_reading_and_reads_on_return() {
        // The offscreen platform cannot put the application behind another one, so this
        // checks the two halves: the pause follows the window's foreground state, and a
        // paused source stops reading and reads once on return.
        const source = findChild(win, "liveSource").item
        verify(source)
        compare(source.paused, !win.foreground)
        verify(!source.paused)
        tryVerify(() => calls("Status") > 0)
        source.paused = true
        wait(400)    // let a read already in flight finish
        const paused = calls("Status")
        wait(1500)   // the stand-in signals StatusChanged every 300 ms
        compare(calls("Status"), paused, "read while in the background")
        source.paused = false
        tryVerify(() => calls("Status") > paused, 2000, "no fresh read on return")
    }

    Component {
        id: spyComponent
        SignalSpy { signalName: "closeRequested" }
    }
}
