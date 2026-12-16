// Fixture mode: ◀ ▶ step through the recorded scenarios.
import QtQuick
import QtTest
import org.kde.kirigami as Kirigami

KeysCase {
    name: "Fixtures"
    args: ["--fixtures", "healthy"]

    function init() {
        openScreen()
        verify(win.scenarios.length > 1)
    }

    function test_right_and_left_cycle_and_wrap() {
        compare(win.current, 0)
        press(Qt.Key_Right)
        compare(win.current, 1)
        press(Qt.Key_Left, 2)
        compare(win.current, win.scenarios.length - 1)
        press(Qt.Key_Right)
        compare(win.current, 0)
    }

    function test_every_scenario_loads() {
        for (let i = 0; i < win.scenarios.length; i++) {
            compare(win.loadError, "", win.scenarios[win.current].id)
            press(Qt.Key_Right)
        }
        compare(win.current, 0)
    }

    function test_pairing_is_read_only_in_fixtures() {
        press(Qt.Key_Down, 2)
        press(Qt.Key_Return)
        verify(card().expanded, "without a bridge, OK on Pairing shows its sources")
    }

    function test_speaker_held_for_video_is_a_normal_state() {
        press(Qt.Key_Down, 3)
        compare(card().appId, "couchside")
        const detail = findChild(card(), "appDetail")
        verify(detail.text !== "Off while a video app is in front", "healthy: Sendspin is playing")
        press(Qt.Key_Right, win.scenarios.findIndex(s => s.id === "speaker_held"))
        compare(win.scenarios[win.current].id, "speaker_held")
        compare(win.loadError, "")
        compare(card().appId, "couchside")
        compare(findChild(card(), "appDetail").text, "Off while a video app is in front")
        verify(Qt.colorEqual(findChild(card(), "appDetail").color, Kirigami.Theme.disabledTextColor),
               "a normal state, in the line's usual colour, not a fault")
    }

    function test_update_is_read_only_in_fixtures() {
        press(Qt.Key_Down)
        compare(card().objectName, "updateCard")
        compare(card().actions.length, 0)
        compare(card().headline, "Unknown", "fixtures come from a bridge without the update key")
        press(Qt.Key_Right)
        compare(win.current, 1, "Left and Right still switch scenarios")
        press(Qt.Key_Return)
        verify(card().expanded, "without a bridge, OK on Update shows its sources")
    }
}
