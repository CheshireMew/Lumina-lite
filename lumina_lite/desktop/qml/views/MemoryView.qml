import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../Theme.js" as Theme
import "../components"

OverlayShell {
    id: root
    objectName: "memoryView"
    title: bridge.tr("memory.title")
    subtitle: bridge.tr("memory.subtitle")
    glyph: "\uE8F1"
    property int tab: 0
    property var selectedItem: ({})
    property string categoryFilter: ""
    property bool showArchived: false

    function accepts(item) {
        if (!item) return false
        if (!showArchived && item.status === "archived") return false
        return !categoryFilter || item.category === categoryFilter
    }

    function reconcileSelectedItem() {
        const selectedId = root.selectedItem.id || ""
        if (!selectedId)
            return
        const items = bridge.memoryItems || []
        for (let index = 0; index < items.length; ++index) {
            if (items[index].id === selectedId) {
                root.selectedItem = items[index]
                memoryEditor.text = items[index].content || ""
                return
            }
        }
        root.selectedItem = ({})
        memoryEditor.clear()
    }

    Component.onCompleted: bridge.refreshMemory()

    Connections {
        target: bridge
        function onMemoryChanged() { root.reconcileSelectedItem() }
    }

    contentItem: [
        RowLayout {
            anchors.fill: parent
            anchors.margins: 18
            spacing: 16

            Surface {
                Layout.preferredWidth: 188
                Layout.fillHeight: true
                surfaceColor: "#80111620"
                Column {
                    anchors.fill: parent
                    anchors.margins: 10
                    spacing: 5
                    Repeater {
                        model: [
                            {"label": bridge.tr("memory.long_term"), "glyph": "\uE8F1"},
                            {"label": bridge.tr("memory.items"), "glyph": "\uE8A5"},
                            {"label": bridge.tr("memory.write_memory"), "glyph": "\uE70F"}
                        ]
                        Button {
                            width: parent.width; height: 46; hoverEnabled: true
                            contentItem: Row {
                                leftPadding: 10; spacing: 10
                                Text { text:modelData.glyph; color:index===root.tab?Theme.accent:Theme.textMuted; font.family:Theme.iconFont; font.pixelSize:15; anchors.verticalCenter:parent.verticalCenter }
                                Text { text:modelData.label; color:index===root.tab?Theme.text:Theme.textMuted; font.family:Theme.font; font.pixelSize:13; font.weight:index===root.tab?Font.DemiBold:Font.Normal; anchors.verticalCenter:parent.verticalCenter }
                            }
                            background: Rectangle { radius:12; color:index===root.tab?"#20E8799A":(parent.hovered?"#10FFFFFF":"transparent"); border.width:index===root.tab?1:0; border.color:"#35E8799A" }
                            onClicked: root.tab = index
                        }
                    }
                    Item { width:1; height:12 }
                    PrimaryButton { width: parent.width; text: bridge.tr("memory.refresh"); glyph:"\uE72C"; subtle:true; onClicked: bridge.refreshMemory() }
                    PrimaryButton { width: parent.width; text: bridge.tr("memory.rebuild"); glyph:"\uE895"; subtle:true; onClicked: bridge.rebuildMemoryIndex() }
                }
            }

            Surface {
                Layout.fillWidth: true
                Layout.fillHeight: true
                surfaceColor: "#65111620"
                StackLayout {
                    id: pages
                    anchors.fill: parent
                    anchors.margins: 20
                    currentIndex: root.tab

                    ScrollView {
                        clip: true
                        Column {
                            width: pages.width - 44
                            spacing: 14
                            SectionTitle { width:parent.width; title:bridge.tr("memory.long_term"); subtitle:bridge.tr("memory.long_term.detail") }
                            Repeater {
                                model: [
                                    {"title":bridge.tr("memory.user_profile"), "key":"user_profile", "accent":Theme.lavender},
                                    {"title":bridge.tr("memory.character_profile"), "key":"character_profile", "accent":Theme.mint},
                                    {"title":bridge.tr("memory.relationship_card"), "key":"relationship_card", "accent":Theme.accent},
                                    {"title":bridge.tr("memory.relationship_summary"), "key":"relationship_summary", "accent":Theme.accent},
                                    {"title":bridge.tr("memory.relationship"), "key":"relationship", "accent":Theme.accent},
                                    {"title":bridge.tr("memory.session_resume_hint"), "key":"session_resume_hint", "accent":Theme.gold},
                                    {"title":bridge.tr("memory.recent_episodes"), "key":"recent_episodes", "accent":Theme.textMuted},
                                    {"title":bridge.tr("memory.episodes"), "key":"episodes", "accent":Theme.textMuted}
                                ]
                                Surface {
                                    width: parent.width
                                    height: Math.max(108, snapshotText.implicitHeight + 58)
                                    surfaceColor: "#701B202D"
                                    Rectangle { x:0; y:18; width:3; height:30; radius:2; color:modelData.accent }
                                    Text { x:18; y:16; text:modelData.title; color:modelData.accent; font.family:Theme.font; font.pixelSize:12; font.weight:Font.DemiBold }
                                    Text { id:snapshotText; x:18; y:43; width:parent.width-36; text:bridge.memorySnapshot[modelData.key] || bridge.tr("memory.empty"); color:Theme.text; font.family:Theme.font; font.pixelSize:13; lineHeight:1.35; wrapMode:Text.Wrap }
                                }
                            }
                        }
                    }

                    Item {
                        RowLayout {
                            anchors.fill: parent
                            spacing: 14
                            ColumnLayout {
                                Layout.fillWidth: true
                                Layout.fillHeight: true
                                Layout.preferredWidth: 1
                                Layout.minimumWidth: 260
                                spacing: 10
                                RowLayout {
                                    Layout.fillWidth: true
                                    StyledCombo {
                                        id: filter
                                        Layout.fillWidth: true
                                        model: [
                                            {"label":bridge.tr("memory.filter_all"),"value":""},
                                            {"label":bridge.tr("main.memory.profile"),"value":"profile"},
                                            {"label":bridge.tr("main.memory.character"),"value":"character"},
                                            {"label":bridge.tr("memory.relationship"),"value":"relationship"},
                                            {"label":bridge.tr("memory.preferences"),"value":"preference"},
                                            {"label":bridge.tr("memory.instructions"),"value":"instruction"},
                                            {"label":bridge.tr("memory.episodes"),"value":"episode"}
                                        ]
                                        textRole:"label"; valueRole:"value"
                                        onCurrentValueChanged: root.categoryFilter = currentValue || ""
                                    }
                                    Toggle { id: archivedToggle; checked:root.showArchived; onToggled:root.showArchived=checked }
                                }
                                ListView {
                                    id: memoryList
                                    Layout.fillWidth: true
                                    Layout.fillHeight: true
                                    clip: true
                                    spacing: 7
                                    model: bridge.memoryItems
                                    delegate: Button {
                                        property bool accepted: root.accepts(modelData)
                                        width: memoryList.width
                                        height: accepted ? 72 : 0
                                        visible: accepted
                                        clip: true
                                        hoverEnabled: true
                                        contentItem: Column {
                                            leftPadding: 12; rightPadding: 8; spacing:4; anchors.verticalCenter:parent.verticalCenter
                                            Row {
                                                spacing: 7
                                                Text { text:modelData.category_label; color:Theme.roleColor(modelData.category); font.family:Theme.font; font.pixelSize:10; font.weight:Font.DemiBold }
                                                Text { text:modelData.status_label; color:Theme.textFaint; font.family:Theme.font; font.pixelSize:10 }
                                            }
                                            Text {
                                                text: modelData.preview || ""
                                                color: Theme.text
                                                font.family: Theme.font
                                                font.pixelSize: 12
                                                width: parent.width - 18
                                                height: implicitHeight
                                                wrapMode: Text.NoWrap
                                                maximumLineCount: 1
                                                elide: Text.ElideRight
                                                clip: true
                                            }
                                            Text { text:modelData.display_time; color:Theme.textFaint; font.family:Theme.font; font.pixelSize:9 }
                                        }
                                        background: Rectangle { radius:13; color:root.selectedItem.id===modelData.id?"#20E8799A":(parent.hovered?"#10FFFFFF":"#08FFFFFF"); border.width:1; border.color:root.selectedItem.id===modelData.id?"#42E8799A":Theme.border }
                                        onClicked: { root.selectedItem=modelData; memoryEditor.text=modelData.content || "" }
                                    }
                                    ScrollBar.vertical: ScrollBar { policy:ScrollBar.AsNeeded }
                                }
                            }
                            Surface {
                                Layout.fillWidth: true
                                Layout.fillHeight: true
                                Layout.preferredWidth: 1
                                Layout.minimumWidth: 260
                                surfaceColor: "#701B202D"
                                ColumnLayout {
                                    anchors.fill: parent; anchors.margins:16; spacing:12
                                    SectionTitle { Layout.fillWidth:true; title:root.selectedItem.category_label || bridge.tr("memory.correct_item"); subtitle:root.selectedItem.display_time || bridge.tr("memory.select_item") }
                                    TextArea { id:memoryEditor; Layout.fillWidth:true; Layout.fillHeight:true; color:Theme.text; placeholderText:bridge.tr("memory.edit_item"); placeholderTextColor:Theme.textFaint; wrapMode:TextArea.Wrap; font.family:Theme.font; font.pixelSize:13; padding:14; background:Rectangle{radius:14;color:"#0CFFFFFF";border.width:1;border.color:memoryEditor.activeFocus?Theme.accent:Theme.border} }
                                    RowLayout {
                                        Layout.fillWidth:true; spacing:8
                                        PrimaryButton { text:bridge.tr("memory.confirm"); visible:root.selectedItem.status==="pending"; onClicked:bridge.confirmMemory(root.selectedItem.id) }
                                        PrimaryButton { text:bridge.tr("memory.archive"); danger:true; visible:!!root.selectedItem.id && root.selectedItem.status!=="archived"; onClicked:bridge.archiveMemory(root.selectedItem.id) }
                                        Item { Layout.fillWidth:true }
                                        PrimaryButton { text:bridge.tr("memory.update"); glyph:"\uE70F"; enabled:!!root.selectedItem.id && memoryEditor.text.trim().length>0; onClicked:bridge.updateMemory(root.selectedItem.id,memoryEditor.text) }
                                    }
                                    RowLayout {
                                        Layout.fillWidth:true; spacing:8
                                        PrimaryButton { text:bridge.tr("memory.confirm_all_pending"); subtle:true; onClicked:bridge.confirmAllMemory() }
                                        PrimaryButton { text:bridge.tr("memory.archive_all_pending"); subtle:true; onClicked:bridge.archiveAllMemory() }
                                    }
                                }
                            }
                        }
                    }

                    Item {
                        Column {
                            width: Math.min(parent.width, 700)
                            anchors.horizontalCenter: parent.horizontalCenter
                            spacing: 14
                            SectionTitle { width:parent.width; title:bridge.tr("memory.write_memory"); subtitle:bridge.tr("memory.write_memory.detail") }
                            LabeledCombo { id:newCategory; width:parent.width; label:bridge.tr("memory.type"); model:["preference","profile","relationship","instruction","character","episode"] }
                            TextArea { id:newMemory; width:parent.width; height:240; color:Theme.text; placeholderText:bridge.tr("memory.placeholder"); placeholderTextColor:Theme.textFaint; wrapMode:TextArea.Wrap; font.family:Theme.font; font.pixelSize:14; padding:16; background:Rectangle{radius:16;color:"#0CFFFFFF";border.width:1;border.color:newMemory.activeFocus?Theme.accent:Theme.border} }
                            PrimaryButton { anchors.right:parent.right; text:bridge.tr("memory.write"); glyph:"\uE70F"; enabled:newMemory.text.trim().length>0; onClicked:{bridge.createMemory(newCategory.combo.currentText,newMemory.text);newMemory.clear();root.tab=1} }
                        }
                    }
                }
            }
        }
    ]
}
