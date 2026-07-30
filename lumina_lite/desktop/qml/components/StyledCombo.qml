import QtQuick
import QtQuick.Controls
import "../Theme.js" as Theme

ComboBox {
    id: root
    property string accessibleName: ""
    implicitHeight: 42
    leftPadding: 14
    rightPadding: 38
    font.family: Theme.font
    font.pixelSize: 13
    Accessible.name: accessibleName || currentText
    Accessible.role: Accessible.ComboBox

    function optionText(item, rowModel) {
        if (!root.textRole)
            return item === undefined || item === null ? "" : String(item)
        if (item && item[root.textRole] !== undefined)
            return String(item[root.textRole])
        if (rowModel && rowModel[root.textRole] !== undefined)
            return String(rowModel[root.textRole])
        return ""
    }

    contentItem: Text {
        leftPadding: 0
        rightPadding: root.indicator.width + root.spacing
        text: root.displayText
        font: root.font
        color: Theme.text
        verticalAlignment: Text.AlignVCenter
        elide: Text.ElideRight
    }
    indicator: Text {
        x: root.width - width - 14
        y: (root.height - height) / 2
        text: "\uE70D"
        color: Theme.textMuted
        font.family: Theme.iconFont
        font.pixelSize: 12
    }
    background: Rectangle {
        radius: Theme.radiusSmall + 2
        color: root.activeFocus ? "#16FFFFFF" : "#0CFFFFFF"
        border.width: 1
        border.color: root.activeFocus ? Theme.accent : Theme.border
    }
    popup: Popup {
        y: root.height + 6
        width: root.width
        implicitHeight: Math.min(contentItem.implicitHeight + 12, 300)
        padding: 6
        background: Rectangle {
            radius: Theme.radius
            color: Theme.panelStrong
            border.width: 1
            border.color: Theme.borderStrong
        }
        contentItem: ListView {
            clip: true
            implicitHeight: contentHeight
            model: root.popup.visible ? root.delegateModel : null
            currentIndex: root.highlightedIndex
            ScrollIndicator.vertical: ScrollIndicator { }
        }
    }
    delegate: ItemDelegate {
        id: comboDelegate
        width: root.width - 12
        height: 38
        highlighted: root.highlightedIndex === index
        Accessible.name: root.optionText(modelData, model)
        Accessible.role: Accessible.ListItem
        contentItem: Text {
            text: root.optionText(modelData, model)
            color: Theme.text
            font.family: Theme.font
            font.pixelSize: 12
            verticalAlignment: Text.AlignVCenter
            elide: Text.ElideRight
        }
        background: Rectangle {
            radius: 9
            color: comboDelegate.highlighted ? "#20FFFFFF" : "transparent"
        }
    }
}
