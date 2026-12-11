// Back on a folded card closes the screen: Escape, Back, Backspace and the mouse's Back button.
// In their own file: the screen calls Qt.quit().
import QtQuick
import QtTest

KeysCase {
    name: "LiveBack"

    function closes(back) {
        openScreen()
        tryCompare(win, "link", "live", 5000)
        const spy = createTemporaryObject(spyComponent, win.contentItem, {target: win})
        verify(!card().expanded)
        back()
        compare(spy.count, 1)
    }

    function test_back_closes_the_screen() {
        closes(() => press(Qt.Key_Escape))
    }

    function test_the_back_key_closes_the_screen() {
        closes(() => press(Qt.Key_Back))
    }

    function test_backspace_closes_the_screen() {
        closes(() => press(Qt.Key_Backspace))
    }

    function test_the_mouse_back_button_closes_the_screen() {
        closes(() => mouseClick(win.contentItem, 20, 20, Qt.BackButton))
    }

    Component {
        id: spyComponent
        SignalSpy { signalName: "closeRequested" }
    }
}
