import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../Theme.js" as Theme
import "../components"

OverlayShell {
    id: root
    title: bridge.tr("history.dialog.title")
    subtitle: bridge.tr("history.dialog.subtitle")
    glyph: "\uE81C"
    Component.onCompleted: bridge.refreshHistoryDates()

    contentItem: [
        Item {
            anchors.fill: parent
            anchors.margins: 20
            GridView {
                id: dates
                anchors.fill: parent
                cellWidth: Math.max(170, width / Math.max(1, Math.floor(width / 190)))
                cellHeight: 96
                clip: true
                model: bridge.historyDates
                delegate: Button {
                    width: dates.cellWidth - 12
                    height: dates.cellHeight - 12
                    hoverEnabled: true
                    contentItem: Column {
                        anchors.centerIn: parent
                        spacing: 6
                        Text { anchors.horizontalCenter:parent.horizontalCenter; text:modelData; color:Theme.text; font.family:Theme.font; font.pixelSize:15; font.weight:Font.DemiBold }
                        Text { anchors.horizontalCenter:parent.horizontalCenter; text:bridge.tr("history.dialog.jump"); color:Theme.accent; font.family:Theme.font; font.pixelSize:10 }
                    }
                    background: Rectangle { radius:16; color:parent.hovered?"#20E8799A":"#0DFFFFFF"; border.width:1; border.color:parent.hovered?"#45E8799A":Theme.border; scale:parent.down?0.97:1; Behavior on scale{NumberAnimation{duration:110;easing.type:Easing.OutCubic}} }
                    onClicked: { bridge.showHistoryDate(modelData); root.closeRequested() }
                }
                ScrollBar.vertical: ScrollBar { policy:ScrollBar.AsNeeded }
            }
            Text {
                visible: bridge.historyDates.length === 0
                anchors.centerIn: parent
                text: bridge.tr("history.dialog.unavailable")
                color: Theme.textMuted
                font.family: Theme.font
                font.pixelSize: 14
            }
        }
    ]
}
