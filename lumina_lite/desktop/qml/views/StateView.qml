import QtQuick
import QtQuick.Controls
import "../Theme.js" as Theme
import "../components"

OverlayShell {
    id: root
    title: bridge.system.tr("main.turn_state.title")
    subtitle: bridge.system.tr("main.turn_state.context")
    glyph: "\uE9D9"
    contentItem: [
        Surface {
            anchors.fill: parent
            anchors.margins: 20
            surfaceColor: "#65111620"
            ScrollView {
                anchors.fill: parent
                anchors.margins: 18
                clip: true
                TextArea {
                    text: bridge.agent.turnStateText
                    color: Theme.text
                    readOnly: true
                    selectByMouse: true
                    wrapMode: TextArea.Wrap
                    font.family: Theme.font
                    font.pixelSize: 13
                    background: null
                }
            }
        }
    ]
}
