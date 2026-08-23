import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../Theme.js" as Theme
import "../components"

OverlayShell {
    id: root
    objectName: "memoryView"
    title: bridge.system.tr("memory.title")
    subtitle: bridge.system.tr("memory.subtitle")
    glyph: "\uE8F1"
    property int tab: 0
    property var selectedItem: ({})
    property string categoryFilter: ""
    property string statusFilter: ""
    property string createRequestId: ""

    function applyFilters() {
        root.selectedItem = ({})
        memoryEditor.clear()
        bridge.memory.setMemoryFilters(root.statusFilter, root.categoryFilter)
    }

    function reconcileSelectedItem() {
        const selectedId = root.selectedItem.id || ""
        if (!selectedId)
            return
        const items = bridge.memory.memoryItems || []
        for (let index = 0; index < items.length; ++index) {
            if (items[index].id === selectedId) {
                root.selectedItem = items[index]
                memoryEditor.text = items[index].content || ""
                editScope.currentIndex = editScope.combo.indexOfValue(items[index].scope_kind || "global")
                return
            }
        }
        root.selectedItem = ({})
        memoryEditor.clear()
    }

    Component.onCompleted: bridge.memory.refreshMemory()

    Connections {
        target: bridge.memory
        function onChanged() { root.reconcileSelectedItem() }
        function onCreateMemoryFinished(requestId, ok, error) {
            if (requestId !== root.createRequestId)
                return
            root.createRequestId = ""
            if (ok) {
                newMemory.clear()
                root.tab = 1
            }
        }
    }

    contentItem: [
        Dialog {
            id: curationRecoveryDialog
            objectName: "curationRecoveryDialog"
            parent: Overlay.overlay
            anchors.centerIn: parent
            width: Math.min(560, parent.width - 40)
            modal: true
            title: bridge.system.tr("memory.curation_recovery.confirm.title")
            standardButtons: Dialog.Ok | Dialog.Cancel
            onAccepted: bridge.memory.resetConversationCuration()
            contentItem: Text {
                objectName: "curationRecoveryConfirmationDetail"
                width: 500
                text: bridge.system.tr("memory.curation_recovery.confirm.detail")
                color: Theme.text
                font.family: Theme.font
                font.pixelSize: 13
                lineHeight: 1.3
                wrapMode: Text.Wrap
            }
        },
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
                            {"label": bridge.system.tr("memory.long_term"), "glyph": "\uE8F1"},
                            {"label": bridge.system.tr("memory.items"), "glyph": "\uE8A5"},
                            {"label": bridge.system.tr("memory.write_memory"), "glyph": "\uE70F"}
                        ]
                        Button {
                            id: memoryTabButton
                            width: parent.width; height: 46; hoverEnabled: true
                            text: modelData.label
                            Accessible.name: text
                            Accessible.role: Accessible.PageTab
                            Accessible.selected: index === root.tab
                            contentItem: Row {
                                leftPadding: 10; spacing: 10
                                Text { text:modelData.glyph; color:index===root.tab?Theme.accent:Theme.textMuted; font.family:Theme.iconFont; font.pixelSize:15; anchors.verticalCenter:parent.verticalCenter }
                                Text { text:modelData.label; color:index===root.tab?Theme.text:Theme.textMuted; font.family:Theme.font; font.pixelSize:13; font.weight:index===root.tab?Font.DemiBold:Font.Normal; anchors.verticalCenter:parent.verticalCenter }
                            }
                            background: Rectangle { radius:12; color:index===root.tab?"#20E8799A":(memoryTabButton.hovered?"#10FFFFFF":"transparent"); border.width:index===root.tab?1:0; border.color:"#35E8799A" }
                            onClicked: root.tab = index
                        }
                    }
                    Item { width:1; height:12 }
                    PrimaryButton { width: parent.width; text: bridge.system.tr("memory.refresh"); glyph:"\uE72C"; subtle:true; onClicked: bridge.memory.refreshMemory() }
                    PrimaryButton { width: parent.width; text: bridge.system.tr("memory.rebuild"); glyph:"\uE895"; subtle:true; onClicked: bridge.memory.rebuildMemoryIndex() }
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
                            SectionTitle { width:parent.width; title:bridge.system.tr("memory.long_term"); subtitle:bridge.system.tr("memory.long_term.detail") }
                            Surface {
                                objectName: "curationRecoveryCard"
                                width: parent.width
                                visible: !!bridge.memory.conversationCurationRecovery.required
                                height: visible ? curationRecoveryContent.implicitHeight + 32 : 0
                                surfaceColor: "#542B2020"
                                border.color: "#80F4B860"
                                Column {
                                    id: curationRecoveryContent
                                    x: 16
                                    y: 16
                                    width: parent.width - 32
                                    spacing: 8
                                    Text {
                                        width: parent.width
                                        text: bridge.system.tr("memory.curation_recovery.title")
                                        color: Theme.gold
                                        font.family: Theme.font
                                        font.pixelSize: 13
                                        font.weight: Font.DemiBold
                                        wrapMode: Text.Wrap
                                    }
                                    Text {
                                        width: parent.width
                                        text: bridge.system.tr("memory.curation_recovery.detail")
                                        color: Theme.text
                                        font.family: Theme.font
                                        font.pixelSize: 12
                                        lineHeight: 1.3
                                        wrapMode: Text.Wrap
                                    }
                                    PrimaryButton {
                                        objectName: "resetConversationCurationButton"
                                        text: bridge.memory.conversationCurationResetRunning
                                            ? bridge.system.tr("common.loading")
                                            : bridge.system.tr("memory.curation_recovery.action")
                                        subtle: true
                                        enabled: !bridge.memory.conversationCurationResetRunning
                                        onClicked: curationRecoveryDialog.open()
                                    }
                                }
                            }
                            Repeater {
                                model: [
                                    {"title":bridge.system.tr("memory.user_profile"), "key":"user_profile", "accent":Theme.lavender},
                                    {"title":bridge.system.tr("memory.character_state"), "key":"character_state", "accent":Theme.mint},
                                    {"title":bridge.system.tr("memory.relationship_state"), "key":"relationship_state", "accent":Theme.accent},
                                    {"title":bridge.system.tr("memory.relationship_summary"), "key":"relationship_summary", "accent":Theme.accent},
                                    {"title":bridge.system.tr("memory.relationship"), "key":"relationship", "accent":Theme.accent},
                                    {"title":bridge.system.tr("memory.session_resume_hint"), "key":"session_resume_hint", "accent":Theme.gold},
                                    {"title":bridge.system.tr("memory.open_loops"), "key":"open_loops", "accent":Theme.gold},
                                    {"title":bridge.system.tr("memory.recent_episodes"), "key":"recent_episodes", "accent":Theme.textMuted},
                                    {"title":bridge.system.tr("memory.episodes"), "key":"episodes", "accent":Theme.textMuted}
                                ]
                                Surface {
                                    width: parent.width
                                    height: Math.max(108, snapshotText.implicitHeight + 58)
                                    surfaceColor: "#701B202D"
                                    Rectangle { x:0; y:18; width:3; height:30; radius:2; color:modelData.accent }
                                    Text { x:18; y:16; text:modelData.title; color:modelData.accent; font.family:Theme.font; font.pixelSize:12; font.weight:Font.DemiBold }
                                    Text { id:snapshotText; x:18; y:43; width:parent.width-36; text:bridge.memory.memorySnapshot[modelData.key] || bridge.system.tr("memory.empty"); color:Theme.text; font.family:Theme.font; font.pixelSize:13; lineHeight:1.35; wrapMode:Text.Wrap }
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
                                        accessibleName: bridge.system.tr("memory.filter_all")
                                        model: [
                                            {"label":bridge.system.tr("memory.filter_all"),"value":""},
                                            {"label":bridge.system.tr("main.memory.profile"),"value":"profile"},
                                            {"label":bridge.system.tr("memory.relationship"),"value":"relationship"},
                                            {"label":bridge.system.tr("memory.preferences"),"value":"preference"},
                                            {"label":bridge.system.tr("memory.instructions"),"value":"instruction"},
                                            {"label":bridge.system.tr("memory.episodes"),"value":"episode"}
                                        ]
                                        textRole:"label"; valueRole:"value"
                                        onActivated: {
                                            root.categoryFilter = currentValue || ""
                                            root.applyFilters()
                                        }
                                    }
                                    StyledCombo {
                                        id: memoryStatusFilter
                                        Layout.fillWidth: true
                                        accessibleName: bridge.system.tr("memory.filter_status")
                                        model: [
                                            {"label":bridge.system.tr("memory.filter_status_all"),"value":""},
                                            {"label":bridge.system.tr("memory.status_active"),"value":"active"},
                                            {"label":bridge.system.tr("memory.status_pending"),"value":"pending"},
                                            {"label":bridge.system.tr("memory.status_archived"),"value":"archived"},
                                            {"label":bridge.system.tr("memory.status_invalid"),"value":"invalid"}
                                        ]
                                        textRole:"label"; valueRole:"value"
                                        onActivated: {
                                            root.statusFilter = currentValue || ""
                                            root.applyFilters()
                                        }
                                    }
                                }
                                ListView {
                                    objectName: "memoryItemList"
                                    id: memoryList
                                    Layout.fillWidth: true
                                    Layout.fillHeight: true
                                    clip: true
                                    spacing: 7
                                    model: bridge.memory.memoryItems
                                    delegate: Button {
                                        id: memoryItemButton
                                        width: memoryList.width
                                        height: 72
                                        clip: true
                                        hoverEnabled: true
                                        text: modelData.preview || bridge.system.tr("memory.empty")
                                        Accessible.name: text
                                        Accessible.description: [modelData.category_label, modelData.status_label, modelData.scope_kind || "global"].join(", ")
                                        Accessible.selected: root.selectedItem.id === modelData.id
                                        contentItem: Column {
                                            leftPadding: 12; rightPadding: 8; spacing:4; anchors.verticalCenter:parent.verticalCenter
                                            Row {
                                                spacing: 7
                                                Text { text:modelData.category_label; color:Theme.roleColor(modelData.category); font.family:Theme.font; font.pixelSize:10; font.weight:Font.DemiBold }
                                                Text { text:modelData.status_label; color:Theme.textFaint; font.family:Theme.font; font.pixelSize:10 }
                                                Text { text:modelData.scope_kind || "global"; color:Theme.textFaint; font.family:Theme.font; font.pixelSize:10 }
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
                                        background: Rectangle { radius:13; color:root.selectedItem.id===modelData.id?"#20E8799A":(memoryItemButton.hovered?"#10FFFFFF":"#08FFFFFF"); border.width:1; border.color:root.selectedItem.id===modelData.id?"#42E8799A":Theme.border }
                                        onClicked: {
                                            root.selectedItem=modelData
                                            memoryEditor.text=modelData.content || ""
                                            editScope.currentIndex = editScope.combo.indexOfValue(modelData.scope_kind || "global")
                                        }
                                    }
                                    ScrollBar.vertical: ScrollBar { policy:ScrollBar.AsNeeded }
                                }
                                RowLayout {
                                    Layout.fillWidth: true
                                    spacing: 8
                                    PrimaryButton {
                                        objectName: "memoryPreviousPageButton"
                                        text: bridge.system.tr("memory.page.previous")
                                        subtle: true
                                        enabled: bridge.memory.memoryHasPrevious
                                        onClicked: bridge.memory.previousMemoryPage()
                                    }
                                    Text {
                                        objectName: "memoryPageSummary"
                                        Layout.fillWidth: true
                                        horizontalAlignment: Text.AlignHCenter
                                        text: bridge.system.trv(
                                            "memory.page.summary",
                                            {
                                                "page": bridge.memory.memoryPage,
                                                "total": bridge.memory.memoryTotal
                                            }
                                        )
                                        color: Theme.textMuted
                                        font.family: Theme.font
                                        font.pixelSize: 11
                                    }
                                    PrimaryButton {
                                        objectName: "memoryNextPageButton"
                                        text: bridge.system.tr("memory.page.next")
                                        subtle: true
                                        enabled: bridge.memory.memoryHasNext
                                        onClicked: bridge.memory.nextMemoryPage()
                                    }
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
                                    SectionTitle { Layout.fillWidth:true; title:root.selectedItem.category_label || bridge.system.tr("memory.correct_item"); subtitle:root.selectedItem.display_time || bridge.system.tr("memory.select_item") }
                                    TextArea { id:memoryEditor; Layout.fillWidth:true; Layout.fillHeight:true; color:Theme.text; placeholderText:bridge.system.tr("memory.edit_item"); placeholderTextColor:Theme.textFaint; wrapMode:TextArea.Wrap; font.family:Theme.font; font.pixelSize:13; padding:14; background:Rectangle{radius:14;color:"#0CFFFFFF";border.width:1;border.color:memoryEditor.activeFocus?Theme.accent:Theme.border} }
                                    LabeledCombo {
                                        id: editScope
                                        Layout.fillWidth: true
                                        visible: root.selectedItem.category === "instruction" || root.selectedItem.category === "episode"
                                        label: bridge.system.tr("memory.scope")
                                        model: [{"label":bridge.system.tr("memory.scope.global"),"value":"global"},{"label":bridge.system.tr("memory.scope.workspace"),"value":"workspace"}]
                                        combo.textRole: "label"
                                        combo.valueRole: "value"
                                    }
                                    RowLayout {
                                        Layout.fillWidth:true; spacing:8
                                        PrimaryButton { text:bridge.system.tr("memory.confirm"); visible:root.selectedItem.status==="pending"; onClicked:bridge.memory.confirmMemory(root.selectedItem.id) }
                                        PrimaryButton { text:bridge.system.tr("memory.archive"); danger:true; visible:!!root.selectedItem.id && root.selectedItem.status!=="archived"; onClicked:bridge.memory.archiveMemory(root.selectedItem.id) }
                                        Item { Layout.fillWidth:true }
                                        PrimaryButton { text:bridge.system.tr("memory.update"); glyph:"\uE70F"; enabled:!!root.selectedItem.id && memoryEditor.text.trim().length>0; onClicked:bridge.memory.updateMemory(root.selectedItem.id,memoryEditor.text,(root.selectedItem.category==="instruction"||root.selectedItem.category==="episode")?(editScope.currentValue||"global"):"global") }
                                    }
                                    RowLayout {
                                        Layout.fillWidth:true; spacing:8
                                        PrimaryButton { text:bridge.system.tr("memory.confirm_all_pending"); subtle:true; onClicked:bridge.memory.confirmAllMemory() }
                                        PrimaryButton { text:bridge.system.tr("memory.archive_all_pending"); subtle:true; onClicked:bridge.memory.archiveAllMemory() }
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
                            SectionTitle { width:parent.width; title:bridge.system.tr("memory.write_memory"); subtitle:bridge.system.tr("memory.write_memory.detail") }
                            LabeledCombo { id:newCategory; width:parent.width; label:bridge.system.tr("memory.type"); model:["preference","profile","relationship","instruction","episode"] }
                            LabeledCombo {
                                id: newScope
                                width: parent.width
                                visible: newCategory.combo.currentText === "instruction" || newCategory.combo.currentText === "episode"
                                label: bridge.system.tr("memory.scope")
                                model: [{"label":bridge.system.tr("memory.scope.global"),"value":"global"},{"label":bridge.system.tr("memory.scope.workspace"),"value":"workspace"}]
                                combo.textRole: "label"
                                combo.valueRole: "value"
                            }
                            TextArea { id:newMemory; width:parent.width; height:240; color:Theme.text; placeholderText:bridge.system.tr("memory.placeholder"); placeholderTextColor:Theme.textFaint; wrapMode:TextArea.Wrap; font.family:Theme.font; font.pixelSize:14; padding:16; background:Rectangle{radius:16;color:"#0CFFFFFF";border.width:1;border.color:newMemory.activeFocus?Theme.accent:Theme.border} }
                            PrimaryButton {
                                anchors.right: parent.right
                                text: root.createRequestId ? bridge.system.tr("common.saving") : bridge.system.tr("memory.write")
                                glyph: "\uE70F"
                                enabled: newMemory.text.trim().length > 0 && !root.createRequestId
                                onClicked: {
                                    root.createRequestId = bridge.memory.createMemory(
                                        newCategory.combo.currentText,
                                        newMemory.text,
                                        newScope.visible ? (newScope.currentValue || "global") : "global"
                                    )
                                }
                            }
                        }
                    }
                }
            }
        }
    ]
}
