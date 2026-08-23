import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../Theme.js" as Theme
import "../components"

Surface {
    id: panel
    required property var controller
    property alias profileListControl: profileList
    Layout.preferredWidth: 248
    Layout.fillHeight: true
    surfaceColor: "#80111620"
    ColumnLayout {
        anchors.fill: parent
        anchors.margins: 10
        spacing: 8
        Text { text: bridge.system.tr("connections.profiles"); color: Theme.textMuted; font.family: Theme.font; font.pixelSize: 11; font.weight: Font.DemiBold; Layout.leftMargin: 8; Layout.topMargin: 6 }
        ListView {
            id: profileList
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            spacing: 4
            model: controller.items
            delegate: Button {
                id: profileButton
                width: profileList.width
                height: 54
                hoverEnabled: true
                text: modelData.name || bridge.system.tr("connections.unnamed_connection")
                Accessible.name: text
                Accessible.description: modelData.api_key
                    ? bridge.system.tr("connections.configured")
                    : bridge.system.tr("connections.provider_preset")
                Accessible.selected: index === controller.selectedIndex
                contentItem: Column {
                    leftPadding: 10
                    anchors.verticalCenter: parent.verticalCenter
                    Text { text: modelData.name || bridge.system.tr("connections.unnamed_connection"); color: index === controller.selectedIndex ? Theme.text : Theme.textMuted; font.family: Theme.font; font.pixelSize: 13; font.weight: index === controller.selectedIndex ? Font.DemiBold : Font.Normal; elide: Text.ElideRight; width: parent.width - 14 }
                    Text { text: modelData.api_key ? bridge.system.tr("connections.configured") : bridge.system.tr("connections.provider_preset"); color: index === controller.selectedIndex ? Theme.accent : Theme.textFaint; font.family: Theme.font; font.pixelSize: 10 }
                }
                background: Rectangle { radius: 12; color: index === controller.selectedIndex ? "#20E8799A" : (profileButton.hovered ? "#0FFFFFFF" : "transparent"); border.width: index === controller.selectedIndex ? 1 : 0; border.color: "#35E8799A" }
                onClicked: {
                    if (!controller.persistProfile())
                        return
                    controller.selectedIndex = index
                    profileList.currentIndex = index
                    controller.beginProfileSession(modelData)
                }
            }
        }
        PrimaryButton {
            Layout.fillWidth: true
            text: bridge.system.tr("connections.new_connection")
            glyph: "\uE710"
            subtle: true
            onClicked: {
                if (!controller.persistProfile())
                    return
                controller.beginProfileSession({"provider_id":"custom","name":bridge.system.tr("connections.unnamed_connection")})
            }
        }
    }
}
