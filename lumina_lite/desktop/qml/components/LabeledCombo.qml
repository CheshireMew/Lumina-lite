import QtQuick

Column {
    id: root
    height: 64
    property string label: ""
    property alias combo: combo
    property alias model: combo.model
    property alias currentIndex: combo.currentIndex
    property alias currentValue: combo.currentValue
    property alias displayText: combo.displayText
    property var optionLabels: {
        const labels = []
        const source = combo.model
        if (!source || source.length === undefined)
            return labels
        for (let index = 0; index < source.length; ++index)
            labels.push(combo.optionText(source[index], source[index]))
        return labels
    }
    spacing: 7
    FormLabel { text: root.label }
    StyledCombo {
        id: combo
        width: parent.width
        height: 42
        accessibleName: root.label
    }
}
