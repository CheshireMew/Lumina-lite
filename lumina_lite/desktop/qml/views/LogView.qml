import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../Theme.js" as Theme
import "../components"

OverlayShell {
    id: root
    title: bridge.system.tr("main.logs.title")
    subtitle: bridge.system.tr("main.logs.context")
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

    Component.onCompleted: bridge.system.refreshLogs()
    Component.onDestruction: bridge.system.cancelDiagnosticExportConfirmation()

    Timer {
        interval: 1500
        running: root.visible
        repeat: true
        onTriggered: bridge.system.refreshLogs()
    }

    contentItem: [
        Dialog {
            id: diagnosticExportDialog
            objectName: "diagnosticExportDialog"
            parent: Overlay.overlay
            anchors.centerIn: parent
            width: Math.min(560, parent.width - 40)
            modal: true
            title: bridge.system.tr("main.logs.export_confirm.title")
            standardButtons: Dialog.Ok | Dialog.Cancel
            onAccepted: bridge.system.exportDiagnosticBundle()
            onRejected: bridge.system.cancelDiagnosticExportConfirmation()
            contentItem: Text {
                objectName: "diagnosticExportDetail"
                width: 500
                text: bridge.system.tr("main.logs.export_confirm.detail")
                color: Theme.text
                font.family: Theme.font
                font.pixelSize: 13
                lineHeight: 1.3
                wrapMode: Text.Wrap
            }
        },
        ColumnLayout {
            anchors.fill: parent
            anchors.margins: 20
            spacing: 12

            RowLayout {
                Layout.fillWidth: true
                Text {
                    Layout.fillWidth: true
                    text: bridge.system.tr("main.logs.tail_notice")
                    color: Theme.textMuted
                    font.family: Theme.font
                    font.pixelSize: 11
                    wrapMode: Text.Wrap
                }
                PrimaryButton {
                    text: bridge.system.tr("main.logs.refresh")
                    subtle: true
                    onClicked: bridge.system.refreshLogs()
                }
                PrimaryButton {
                    text: bridge.system.tr("main.logs.latest")
                    subtle: true
                    onClicked: logText.cursorPosition = logText.length
                }
                PrimaryButton {
                    text: bridge.system.tr("settings.logs.open")
                    subtle: true
                    onClicked: bridge.system.openLogFolder()
                }
                PrimaryButton {
                    objectName: "diagnosticExportButton"
                    text: bridge.system.tr("main.logs.export")
                    subtle: true
                    onClicked: {
                        if (bridge.system.beginDiagnosticExportConfirmation())
                            diagnosticExportDialog.open()
                    }
                }
            }

            RowLayout {
                Layout.fillWidth: true
                TextField {
                    id: searchField
                    Layout.fillWidth: true
                    placeholderText: bridge.system.tr("main.logs.search")
                    color: Theme.text
                    selectByMouse: true
                    font.family: Theme.font
                    onAccepted: root.findNext()
                    background: Rectangle { radius: 10; color: "#0CFFFFFF"; border.width: 1; border.color: searchField.activeFocus ? Theme.accent : Theme.border }
                }
                PrimaryButton {
                    text: bridge.system.tr("main.logs.find_next")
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
                        text: bridge.system.logText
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
