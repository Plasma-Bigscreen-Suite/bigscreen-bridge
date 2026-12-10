// main.qml when KDE Bigscreen UI cannot be used: run with tests/qml-shadow first on
// QML_IMPORT_PATH (run.sh does), which puts an org.kde.bigscreen.ui there that has no types,
// wherever the real one is installed. No bridge on the bus: the screen must not even look.
import QtQuick
import QtTest

TestCase {
    name: "MissingModule"
    width: 1280
    height: 720
    visible: true
    when: windowShown

    property var win: null

    function init() {
        const component = Qt.createComponent(Qt.resolvedUrl("../../main.qml"))
        compare(component.status, Component.Ready, component.errorString())
        win = component.createObject(null, {ourArgs: []})
        verify(win, "main.qml did not open")
    }

    function cleanup() {
        if (win) {
            win.destroy()
            win = null
        }
    }

    function problemPage() {
        return findChild(win.contentItem, "missingModule")
    }

    function page() {
        return findChild(win.contentItem, "page")
    }

    function texts(item) {
        let found = []
        if (typeof item.text === "string")
            found.push(item.text)
        for (const child of item.children)
            found = found.concat(texts(child))
        return found
    }

    // T20, T21: the page is not loaded, and the message is shown and focused in its place.
    function test_message_is_shown_instead_of_the_page() {
        verify(page().status !== Loader.Ready)
        compare(page().item, null)
        const message = problemPage()
        verify(message.visible)
        verify(message.focus)
        const text = texts(message).join("\n")
        verify(text.indexOf("Bridge Status cannot open") >= 0, text)
        verify(text.indexOf("org.kde.bigscreen.ui") >= 0, text)
        verify(text.indexOf("bigscreen-suite doctor") >= 0, text)
        verify(text.indexOf("The bridge itself keeps working") >= 0, text)
        compare(findChild(win.contentItem, "cards"), null, "no card list without the library")
        compare(findChild(win.contentItem, "liveSource").active, false, "the bridge is not read for nothing")
    }

    // OK, Select, Space and every Back close the window; other keys do not.
    function test_ok_and_back_close_the_window() {
        const keys = [[Qt.Key_Return, true], [Qt.Key_Enter, true], [Qt.Key_Select, true], [Qt.Key_Space, true],
                      [Qt.Key_Escape, true], [Qt.Key_Back, true], [Qt.Key_Backspace, true],
                      [Qt.Key_Down, false], [Qt.Key_Left, false]]
        for (const [key, closes] of keys) {
            cleanup()
            init()
            verify(win.visible)
            // Keys go to the active window.
            win.requestActivate()
            tryVerify(() => win.active, 5000, "the screen never became the active window")
            verify(problemPage().activeFocus)
            keyClick(key)
            compare(win.visible, !closes, "key " + key)
        }
    }
}
