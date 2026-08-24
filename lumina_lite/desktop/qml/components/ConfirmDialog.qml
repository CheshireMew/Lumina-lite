import QtQuick
import QtQuick.Controls
import "../Theme.js" as Theme

Dialog {
    id: root
    property string message: ""
    property string acceptText: I18n.tr("common.confirm")
    property string cancelText: I18n.tr("common.cancel")
    property bool destructive: false

    implicitHeight: 224
    padding: 0
    modal: true
    closePolicy: Popup.CloseOnEscape

    background: Rectangle {
        radius: Theme.radiusLarge
        color: Theme.panelStrong
        border.width: 1
        border.color: Theme.borderStrong
    }

    header: Item {
        implicitHeight: 62
        Text {
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            anchors.leftMargin: 22
            anchors.rightMargin: 22
            text: root.title
            color: Theme.text
            font.family: Theme.font
            font.pixelSize: 16
            font.weight: Font.DemiBold
            elide: Text.ElideRight
        }
        Rectangle {
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.bottom: parent.bottom
            height: 1
            color: Theme.border
        }
    }

    contentItem: Item {
        implicitHeight: 86
        Accessible.role: Accessible.Dialog
        Accessible.name: root.title
        Accessible.description: root.message
        Text {
            anchors.fill: parent
            anchors.margins: 22
            text: root.message
            color: Theme.textMuted
            font.family: Theme.font
            font.pixelSize: 13
            lineHeight: 1.3
            wrapMode: Text.Wrap
        }
    }

    footer: Item {
        implicitHeight: 76
        Row {
            anchors.right: parent.right
            anchors.bottom: parent.bottom
            anchors.margins: 18
            spacing: 10
            PrimaryButton {
                text: root.cancelText
                subtle: true
                onClicked: root.reject()
            }
            PrimaryButton {
                text: root.acceptText
                danger: root.destructive
                onClicked: root.accept()
            }
        }
    }
}
