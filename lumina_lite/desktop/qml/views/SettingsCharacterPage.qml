import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../Theme.js" as Theme
import "../components"

ScrollView {
    id: page
    required property var controller
    property alias avatarControl: avatar
    property alias characterNameField: characterName
    property alias userNameField: userName
    property alias systemPromptField: systemPrompt
    property alias assertivenessSlider: assertiveness
    property alias warmthSlider: warmth
    property alias playfulnessSlider: playfulness
    property alias candorSlider: candor
    property alias initiativeSlider: initiative
    readonly property var importPreview: bridge.avatar.avatarImportPreview || ({})
    readonly property var importMotions: importPreview.motions || []

    function load(snapshot) {
        userName.text = snapshot.companion.userName || ""
        characterName.text = snapshot.companion.displayName || ""
        systemPrompt.text = snapshot.companion.systemPrompt || ""
        const roleState = snapshot.roleState || {}
        const axes = roleState.character_axes || {}
        assertiveness.value = Number(axes.assertiveness || 0)
        warmth.value = Number(axes.warmth || 0)
        playfulness.value = Number(axes.playfulness || 0)
        candor.value = Number(axes.candor || 0)
        initiative.value = Number(axes.initiative || 0)
    }

    function patch() {
        const avatarItem = (controller.snapshot.avatars || [])[avatar.currentIndex] || {}
        return {
            "companion": {
                "avatar_id": avatarItem.avatar_id || controller.snapshot.companion.avatarId,
                "display_name": characterName.text.trim(),
                "user_name": userName.text.trim(),
                "system_prompt": systemPrompt.text.trim()
            }
        }
    }

    function roleAxes() {
        return {
            "assertiveness": assertiveness.value,
            "warmth": warmth.value,
            "playfulness": playfulness.value,
            "candor": candor.value,
            "initiative": initiative.value
        }
    }
    clip: true
    Column {
        width: page.width - 44
        spacing: 16
        SectionTitle { width: parent.width; title: I18n.tr("settings.character.title"); subtitle: I18n.tr("settings.character.subtitle") }
        LabeledCombo { id: avatar; width: parent.width; label: I18n.tr("settings.character"); model: controller.snapshot.avatars || []; combo.textRole: "display_name"; combo.onActivated: controller.scheduleSave(true) }
        Row {
            width: parent.width
            spacing: 10
            PrimaryButton {
                text: I18n.tr("avatar.import.action")
                glyph: "\uE898"
                subtle: true
                enabled: !bridge.avatar.avatarImportBusy
                onClicked: bridge.avatar.chooseAvatarPackage()
            }
            Text {
                width: parent.width - 120
                anchors.verticalCenter: parent.verticalCenter
                text: I18n.tr("avatar.import.hint")
                color: Theme.textMuted
                font.family: Theme.font
                font.pixelSize: 11
                wrapMode: Text.Wrap
            }
        }
        Surface {
            width: parent.width
            visible: (page.importPreview.avatar_id || "").length > 0
            height: visible ? avatarImportContent.implicitHeight + 28 : 0
            surfaceColor: "#461A2230"
            ColumnLayout {
                id: avatarImportContent
                anchors.fill: parent
                anchors.margins: 14
                spacing: 7
                Text { Layout.fillWidth:true; text:(page.importPreview.display_name || "") + " · " + (page.importPreview.avatar_id || ""); color:Theme.text; font.family:Theme.font; font.pixelSize:14; font.weight:Font.DemiBold }
                Text { Layout.fillWidth:true; text:I18n.trv("avatar.import.preview", {"motions":page.importPreview.motion_count || 0,"frames":page.importPreview.frame_count || 0,"files":page.importPreview.file_count || 0}); color:Theme.textMuted; font.family:Theme.font; font.pixelSize:11 }
                RowLayout {
                    Layout.fillWidth:true
                    ComboBox { id:motionPreview; Layout.preferredWidth:180; model:page.importMotions; textRole:"name" }
                    Image {
                        Layout.preferredWidth:180; Layout.preferredHeight:180
                        fillMode:Image.PreserveAspectFit
                        source:motionPreview.currentIndex>=0 && motionPreview.currentIndex<page.importMotions.length ? (page.importMotions[motionPreview.currentIndex].preview_url || "") : ""
                        asynchronous:true; cache:false
                    }
                    ColumnLayout {
                        Layout.fillWidth:true
                        readonly property var selected:motionPreview.currentIndex>=0 && motionPreview.currentIndex<page.importMotions.length ? page.importMotions[motionPreview.currentIndex] : ({})
                        Text { Layout.fillWidth:true; text:I18n.trv("avatar.import.motion.detail", {"frames":parent.selected.frame_count || 0,"fps":parent.selected.fps || 0,"fallback":parent.selected.fallback || "—"}); color:Theme.textMuted; font.family:Theme.font; font.pixelSize:11; wrapMode:Text.Wrap }
                        Text { Layout.fillWidth:true; visible:(parent.selected.missing_frame_count || 0)>0; text:I18n.trv("avatar.import.motion.missing", {"count":parent.selected.missing_frame_count || 0}); color:Theme.warning; font.family:Theme.font; font.pixelSize:11; wrapMode:Text.Wrap }
                        Text { Layout.fillWidth:true; visible:!!parent.selected.fallback_used; text:I18n.tr("avatar.import.motion.fallback_used"); color:Theme.warning; font.family:Theme.font; font.pixelSize:11; wrapMode:Text.Wrap }
                    }
                }
                Text { Layout.fillWidth:true; visible:(page.importPreview.warnings || []).length>0; text:(page.importPreview.warnings || []).join("\n"); color:Theme.warning; font.family:Theme.font; font.pixelSize:11; wrapMode:Text.Wrap }
                FormLabel { text:I18n.tr("avatar.import.affect_mapping") }
                Repeater {
                    model:["neutral","happy","sad","sleepy","thinking","listening","serious"]
                    RowLayout {
                        id:affectRow
                        required property var modelData
                        Layout.fillWidth:true
                        property string affect:modelData
                        Text { Layout.preferredWidth:110; text:I18n.tr("avatar.affect." + affectRow.affect); color:Theme.textMuted; font.family:Theme.font; font.pixelSize:11 }
                        ComboBox {
                            id:affectMotion
                            Layout.fillWidth:true
                            model:page.importMotions
                            textRole:"name"
                            currentIndex: {
                                const target=(page.importPreview.affect_mapping || {})[affectRow.affect] || ""
                                for(let index=0; index<page.importMotions.length; ++index)
                                    if((page.importMotions[index].name || "")===target) return index
                                return page.importMotions.length > 0 ? 0 : -1
                            }
                            onActivated: if(currentIndex>=0) bridge.avatar.setAvatarImportAffectMotion(affectRow.affect,page.importMotions[currentIndex].name || "")
                        }
                    }
                }
                PrimaryButton { Layout.alignment:Qt.AlignRight; text:I18n.tr("avatar.import.confirm"); enabled:!bridge.avatar.avatarImportBusy; onClicked:bridge.avatar.confirmAvatarImport() }
            }
        }
        LabeledField {
            id: characterName
            objectName: "characterNameField"
            width: parent.width
            label: I18n.tr("settings.character_name")
            placeholderText: controller.selectedAvatarDefaultName()
            field.maximumLength: controller.textMaximum("companion.display_name")
            field.onEditingFinished: controller.scheduleSave(false)
        }
        LabeledField {
            id: userName
            width: parent.width
            label: I18n.tr("settings.user_name")
            field.maximumLength: controller.textMaximum("companion.user_name")
            field.onEditingFinished: controller.scheduleSave(false)
        }
        FormLabel { text: I18n.tr("settings.system_prompt") }
        BoundedTextArea {
            id: systemPrompt; width: parent.width; height: 210
            color: Theme.text; placeholderTextColor: Theme.textFaint; wrapMode: TextArea.Wrap
            font.family: Theme.font; font.pixelSize: 13; padding: 14
            characterLimit: controller.textMaximum("companion.system_prompt")
            background: Rectangle { radius: 14; color: "#0CFFFFFF"; border.width: 1; border.color: systemPrompt.activeFocus ? Theme.accent : Theme.border }
            onActiveFocusChanged: if (!activeFocus) controller.scheduleSave(false)
        }
        Text {
            width: parent.width
            horizontalAlignment: Text.AlignRight
            text: I18n.trv(
                "settings.character_count",
                {
                    "count": systemPrompt.text.length,
                    "limit": systemPrompt.characterLimit
                }
            )
            color: Theme.textFaint
            font.family: Theme.font
            font.pixelSize: 11
        }
        SectionTitle { width: parent.width; title: I18n.tr("settings.personality.title"); subtitle: I18n.tr("settings.personality.subtitle") }
        LabeledSlider { id: assertiveness; width: parent.width; label: I18n.tr("settings.personality.assertiveness"); onValueCommitted: controller.saveRoleAxes() }
        LabeledSlider { id: warmth; width: parent.width; label: I18n.tr("settings.personality.warmth"); onValueCommitted: controller.saveRoleAxes() }
        LabeledSlider { id: playfulness; width: parent.width; label: I18n.tr("settings.personality.playfulness"); onValueCommitted: controller.saveRoleAxes() }
        LabeledSlider { id: candor; width: parent.width; label: I18n.tr("settings.personality.candor"); onValueCommitted: controller.saveRoleAxes() }
        LabeledSlider { id: initiative; width: parent.width; label: I18n.tr("settings.personality.initiative"); onValueCommitted: controller.saveRoleAxes() }
        FormLabel { text: I18n.tr("settings.personality.manual") }
        Text {
            width: parent.width
            visible: controller.manualTendencies().length === 0
            text: I18n.tr("settings.personality.manual_empty")
            color: Theme.textMuted
            font.family: Theme.font
            font.pixelSize: 12
            wrapMode: Text.Wrap
        }
        Repeater {
            model: controller.manualTendencies()
            delegate: Surface {
                id: manualTendencyCard
                required property var modelData
                width: parent.width
                height: manualTendencyContent.implicitHeight + 24
                surfaceColor: Theme.panelSoft
                Column {
                    id: manualTendencyContent
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.top: parent.top
                    anchors.margins: 12
                    spacing: 8
                    BoundedTextArea {
                        id: manualTendencyEditor
                        width: parent.width
                        height: Math.max(76, contentHeight + 28)
                        text: modelData.content || ""
                        color: Theme.text
                        placeholderTextColor: Theme.textFaint
                        wrapMode: TextArea.Wrap
                        font.family: Theme.font
                        font.pixelSize: 13
                        padding: 12
                        characterLimit: controller.textMaximum(
                            "role.tendency_content"
                        )
                        enabled: !bridge.settings.roleTendencyBusy
                        background: Rectangle {
                            radius: 12
                            color: "#0CFFFFFF"
                            border.width: 1
                            border.color: manualTendencyEditor.activeFocus
                                          ? Theme.accent
                                          : Theme.border
                        }
                        onActiveFocusChanged: {
                            const content = text.trim()
                            if (!activeFocus
                                    && content.length > 0
                                    && content !== (modelData.content || ""))
                                bridge.settings.saveRoleTendency(
                                    modelData.id || "",
                                    content
                                )
                        }
                    }
                    Row {
                        width: parent.width
                        spacing: 10
                        Text {
                            width: parent.width - archiveManualTendency.width - 10
                            text: I18n.trv(
                                "settings.character_count",
                                {
                                    "count": manualTendencyEditor.text.length,
                                    "limit": manualTendencyEditor.characterLimit
                                }
                            )
                            color: Theme.textFaint
                            font.family: Theme.font
                            font.pixelSize: 11
                        }
                        PrimaryButton {
                            id: archiveManualTendency
                            text: I18n.tr(
                                "settings.personality.archive"
                            )
                            danger: true
                            enabled: !bridge.settings.roleTendencyBusy
                            onClicked: bridge.settings.archiveRoleTendency(
                                modelData.id || ""
                            )
                        }
                    }
                }
            }
        }
        FormLabel {
            text: I18n.tr(
                "settings.personality.manual_add"
            )
        }
        BoundedTextArea {
            id: newManualTendency
            objectName: "newManualTendencyField"
            width: parent.width
            height: 96
            color: Theme.text
            placeholderText: I18n.tr(
                "settings.personality.manual_placeholder"
            )
            placeholderTextColor: Theme.textFaint
            wrapMode: TextArea.Wrap
            font.family: Theme.font
            font.pixelSize: 13
            padding: 14
            characterLimit: controller.textMaximum(
                "role.tendency_content"
            )
            enabled: !bridge.settings.roleTendencyBusy
            background: Rectangle {
                radius: 14
                color: "#0CFFFFFF"
                border.width: 1
                border.color: newManualTendency.activeFocus
                              ? Theme.accent
                              : Theme.border
            }
        }
        Row {
            width: parent.width
            spacing: 10
            Text {
                width: parent.width - addManualTendency.width - 10
                text: I18n.trv(
                    "settings.character_count",
                    {
                        "count": newManualTendency.text.length,
                        "limit": newManualTendency.characterLimit
                    }
                )
                color: Theme.textFaint
                font.family: Theme.font
                font.pixelSize: 11
            }
            PrimaryButton {
                id: addManualTendency
                objectName: "addManualTendencyButton"
                text: I18n.tr(
                    "settings.personality.add"
                )
                enabled: !bridge.settings.roleTendencyBusy
                         && newManualTendency.text.trim().length > 0
                onClicked: bridge.settings.saveRoleTendency(
                    "",
                    newManualTendency.text.trim()
                )
            }
        }
        FormLabel { text: I18n.tr("settings.personality.learned") }
        Text {
            width: parent.width
            visible: controller.learnedTendencies().length === 0
            text: I18n.tr(
                "settings.personality.learned_empty"
            )
            color: Theme.textMuted
            font.family: Theme.font
            font.pixelSize: 12
            wrapMode: Text.Wrap
        }
        Repeater {
            model: controller.learnedTendencies()
            delegate: RowLayout {
                required property var modelData
                width: parent.width
                TextArea {
                    id: learnedTendency
                    Layout.fillWidth: true
                    Layout.preferredHeight: Math.max(
                        68,
                        contentHeight + 24
                    )
                    text: modelData.content || ""
                    readOnly: true
                    selectByMouse: true
                    wrapMode: TextArea.Wrap
                    color: Theme.text
                    font.family: Theme.font
                    font.pixelSize: 12
                    padding: 12
                    hoverEnabled: true
                    ToolTip.visible: hovered
                    ToolTip.text: JSON.stringify(modelData.evidence || [])
                    background: Rectangle {
                        radius: 12
                        color: "#0CFFFFFF"
                        border.width: 1
                        border.color: Theme.border
                    }
                }
                PrimaryButton {
                    text: I18n.tr(
                        "settings.personality.confirm_manual"
                    )
                    subtle: true
                    enabled: !bridge.settings.roleTendencyBusy
                    onClicked: bridge.settings.confirmRoleTendency(
                        modelData.content || ""
                    )
                    ToolTip.visible: hovered
                    ToolTip.text: I18n.tr(
                        "settings.personality.confirm_manual_detail"
                    )
                    hoverEnabled: true
                }
            }
        }
        PrimaryButton {
            text: I18n.tr("settings.personality.reset")
            danger: true
            onClicked: bridge.settings.resetAutomaticRoleGrowth()
        }
        Item { width: 1; height: 12 }
    }
}
