import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../Theme.js" as Theme
import "../components"

OverlayShell {
    id: root
    title: bridge.tr("main.logs.title")
    subtitle: bridge.tr("main.logs.context")
    glyph: "\uE9D2"

    function findNext() {
        const needle = searchField.text.trim()
        if (!needle.length) return
        let start = logText.selectionEnd > logText.selectionStart ? logText.selectionEnd : logText.cursorPosition
        let found = logText.text.indexOf(needle, start)
        if (found < 0) found = logText.text.indexOf(needle)
        if (found >= 0) {
            logText.select(found, found + needle.length)
            logText.forceActiveFocus()
        }
    }

    Component.onCompleted: bridge.refreshLogs()

    Timer {
        interval: 1500
        running: root.visible
        repeat: true
        onTriggered: bridge.refreshLogs()
    }

    contentItem: [
        ColumnLayout {
            anchors.fill: parent
            anchors.margins: 20
            spacing: 12

            RowLayout {
                Layout.fillWidth: true
                Text {
                    Layout.fillWidth: true
                    text: bridge.tr("main.logs.tail_notice")
                    color: Theme.textMuted
                    font.family: Theme.font
                    font.pixelSize: 11
                    wrapMode: Text.Wrap
                }
                PrimaryButton {
                    text: bridge.tr("main.logs.refresh")
                    subtle: true
                    onClicked: bridge.refreshLogs()
                }
                PrimaryButton {
                    text: bridge.tr("main.logs.latest")
                    subtle: true
                    onClicked: logText.cursorPosition = logText.length
                }
                PrimaryButton {
                    text: bridge.tr("settings.logs.open")
                    subtle: true
                    onClicked: bridge.openLogFolder()
                }
                PrimaryButton {
                    text: bridge.tr("main.logs.export")
                    subtle: true
                    onClicked: bridge.exportDiagnosticBundle()
                }
            }

            RowLayout {
                Layout.fillWidth: true
                TextField {
                    id: searchField
                    Layout.fillWidth: true
                    placeholderText: bridge.tr("main.logs.search")
                    color: Theme.text
                    selectByMouse: true
                    font.family: Theme.font
                    onAccepted: root.findNext()
                    background: Rectangle { radius: 10; color: "#0CFFFFFF"; border.width: 1; border.color: searchField.activeFocus ? Theme.accent : Theme.border }
                }
                PrimaryButton {
                    text: bridge.tr("main.logs.find_next")
                    subtle: true
                    enabled: searchField.text.trim().length > 0
                    onClicked: root.findNext()
                }
            }

            Surface {
                Layout.fillWidth: true
                Layout.fillHeight: true
                surfaceColor: "#65111620"
                ScrollView {
                    anchors.fill: parent
                    anchors.margins: 14
                    clip: true
                    TextArea {
                        id: logText
                        text: bridge.logText
                        color: Theme.text
                        readOnly: true
                        selectByMouse: true
                        wrapMode: TextArea.NoWrap
                        font.family: "Consolas"
                        font.pixelSize: 12
                        background: null
                    }
                }
            }
        }
    ]
}
