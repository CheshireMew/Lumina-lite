import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../Theme.js" as Theme
import "../components"

OverlayShell {
    id: root
    title: I18n.tr("history.dialog.title")
    subtitle: I18n.tr("history.dialog.subtitle")
    glyph: "\uE81C"
    Component.onCompleted: bridge.conversation.refreshHistoryDates()

    contentItem: [
        Item {
            anchors.fill: parent
            anchors.margins: 20
            ColumnLayout {
                anchors.fill: parent
                spacing: 14
                RowLayout {
                    Layout.fillWidth: true
                    spacing: 10
                    TextField {
                        id: searchField
                        Layout.fillWidth: true
                        placeholderText: I18n.tr("history.search.placeholder")
                        selectByMouse: true
                        onAccepted: root.runSearch()
                    }
                    PrimaryButton {
                        text: I18n.tr("history.search.action")
                        glyph: "\uE721"
                        onClicked: root.runSearch()
                    }
                    PrimaryButton {
                        visible: bridge.conversation.historySearchActive
                        text: I18n.tr("history.search.clear")
                        subtle: true
                        onClicked: {
                            searchField.clear()
                            dateFrom.clear(); dateTo.clear(); kindFilter.currentIndex=0; workspaceFilter.currentIndex=0
                            bridge.conversation.searchHistoryFiltered("", {})
                        }
                    }
                }
                RowLayout {
                    Layout.fillWidth:true
                    spacing:10
                    TextField { id:dateFrom; Layout.fillWidth:true; placeholderText:I18n.tr("history.filter.date_from") }
                    TextField { id:dateTo; Layout.fillWidth:true; placeholderText:I18n.tr("history.filter.date_to") }
                    ComboBox {
                        id:kindFilter
                        Layout.preferredWidth:150
                        textRole:"label"; valueRole:"value"
                        model:[
                            {"label":I18n.tr("history.filter.kind.all"),"value":"all"},
                            {"label":I18n.tr("history.filter.kind.conversation"),"value":"conversation"},
                            {"label":I18n.tr("history.filter.kind.memory"),"value":"memory"},
                            {"label":I18n.tr("history.filter.kind.task"),"value":"task"}
                        ]
                    }
                    ComboBox { id:workspaceFilter; Layout.preferredWidth:210; textRole:"label"; valueRole:"value"; model:bridge.conversation.historyWorkspaceOptions }
                }
                Item {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
            GridView {
                id: dates
                anchors.fill: parent
                visible: !bridge.conversation.historySearchActive
                cellWidth: Math.max(170, width / Math.max(1, Math.floor(width / 190)))
                cellHeight: 96
                clip: true
                model: bridge.conversation.historyDates
                delegate: Button {
                    id: historyDateButton
                    width: dates.cellWidth - 12
                    height: dates.cellHeight - 12
                    hoverEnabled: true
                    text: modelData
                    Accessible.name: text
                    Accessible.description: I18n.tr("history.dialog.jump")
                    contentItem: Column {
                        anchors.centerIn: parent
                        spacing: 6
                        Text { anchors.horizontalCenter:parent.horizontalCenter; text:modelData; color:Theme.text; font.family:Theme.font; font.pixelSize:15; font.weight:Font.DemiBold }
                        Text { anchors.horizontalCenter:parent.horizontalCenter; text:I18n.tr("history.dialog.jump"); color:Theme.accent; font.family:Theme.font; font.pixelSize:10 }
                    }
                    background: Rectangle { radius:16; color:historyDateButton.hovered?"#20E8799A":"#0DFFFFFF"; border.width:1; border.color:historyDateButton.hovered?"#45E8799A":Theme.border; scale:historyDateButton.down?0.97:1; Behavior on scale{NumberAnimation{duration:110;easing.type:Easing.OutCubic}} }
                    onClicked: { bridge.conversation.showHistoryDate(modelData); root.closeRequested() }
                }
                ScrollBar.vertical: ScrollBar { policy:ScrollBar.AsNeeded }
            }
            Text {
                visible: dates.visible && bridge.conversation.historyDates.length === 0
                anchors.centerIn: parent
                text: I18n.tr("history.dialog.unavailable")
                color: Theme.textMuted
                font.family: Theme.font
                font.pixelSize: 14
            }
                    ListView {
                        id: searchResults
                        anchors.fill: parent
                        visible: !dates.visible
                        spacing: 10
                        clip: true
                        model: bridge.conversation.historySearchResults
                        delegate: Button {
                            id: resultButton
                            width: searchResults.width
                            height: resultContent.implicitHeight + 26
                            hoverEnabled: true
                            contentItem: Column {
                                id: resultContent
                                width: parent.width
                                spacing: 5
                                Text { width:parent.width; text:modelData.time || ""; color:Theme.accent; font.family:Theme.font; font.pixelSize:11; elide:Text.ElideRight }
                                Text { width:parent.width; text:modelData.user_message || ""; color:Theme.text; font.family:Theme.font; font.pixelSize:13; font.weight:Font.DemiBold; elide:Text.ElideRight }
                                Text { width:parent.width; text:modelData.assistant_message || ""; color:Theme.textMuted; font.family:Theme.font; font.pixelSize:12; maximumLineCount:2; elide:Text.ElideRight; wrapMode:Text.Wrap }
                            }
                            background: Rectangle { radius:14; color:resultButton.hovered?"#18FFFFFF":"#0DFFFFFF"; border.width:1; border.color:resultButton.hovered?"#45E8799A":Theme.border }
                            onClicked: {
                                if (bridge.conversation.openHistorySearchResult(modelData.id || ""))
                                    root.closeRequested()
                            }
                        }
                        ScrollBar.vertical: ScrollBar { policy:ScrollBar.AsNeeded }
                    }
                    Text {
                        visible: !dates.visible && bridge.conversation.historySearchResults.length === 0
                        anchors.centerIn: parent
                        text: I18n.tr("history.search.empty")
                        color: Theme.textMuted
                        font.family: Theme.font
                        font.pixelSize: 14
                    }
                }
            }
        }
    ]

    function runSearch() {
        bridge.conversation.searchHistoryFiltered(searchField.text, {
            "date_from":dateFrom.text,
            "date_to":dateTo.text,
            "kind":kindFilter.currentValue || "all",
            "workspace_root":workspaceFilter.currentValue || ""
        })
    }
}
