import QtQuick

Column {
    id: root
    height: errorText.length > 0 ? 84 : 64
    property string label: ""
    property string errorText: ""
    property alias text: field.text
    property alias placeholderText: field.placeholderText
    property alias echoMode: field.echoMode
    property alias readOnly: field.readOnly
    property alias field: field
    spacing: 7
    FormLabel { text: root.label }
    Field {
        id: field
        width: parent.width
        height: 42
        label: root.label
        Accessible.name: root.label
        Accessible.role: Accessible.EditableText
        Accessible.description: root.errorText
    }
    Text {
        width: parent.width
        visible: root.errorText.length > 0
        text: root.errorText
        color: "#FF7B8B"
        font.pixelSize: 11
        wrapMode: Text.Wrap
    }
}
