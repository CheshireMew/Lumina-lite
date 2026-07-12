import QtQuick

Column {
    id: root
    height: 64
    property string label: ""
    property alias text: field.text
    property alias placeholderText: field.placeholderText
    property alias echoMode: field.echoMode
    property alias readOnly: field.readOnly
    property alias field: field
    spacing: 7
    FormLabel { text: root.label }
    Field { id: field; width: parent.width; height: 42; label: root.label }
}
