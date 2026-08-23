import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../Theme.js" as Theme
import "../components"

Surface {
    id: editor
    required property var controller
    signal deleteRequested()
    property alias profileIdField: profileId
    property alias providerIdField: providerId
    property alias chatEndpointField: chatEndpoint
    property alias openaiBaseField: openaiBase
    property alias anthropicBaseField: anthropicBase
    property alias executionApiField: executionApi
    property alias profileNameField: profileName
    property alias apiKeyField: apiKey
    property alias chatModelField: chatModel
    property alias executionModelField: executionModel
    property alias executionApiChoiceControl: executionApiChoice
    property alias contextTokensField: contextTokens
    property alias outputTokensField: outputTokens
    property alias heavyModelField: heavyModel
    property alias balancedModelField: balancedModel
    property alias lightModelField: lightModel
    property alias subagentModelField: subagentModel
    property alias effortLevelField: effortLevel
    property bool loading: true
    property bool dirty: false
    property bool savePending: false
    property string storedApiKey: ""
    property int sessionCounter: 0
    property string sessionId: ""
    property int revision: 0
    property string pendingSaveSessionId: ""
    property int pendingSaveRevision: -1
    property bool advancedExpanded: false
    property var validationErrors: ({})

    function isReadOnly() {
        return providerId.text === "echo"
    }

    function validationError(fieldName) {
        return validationErrors[fieldName] || ""
    }

    function validateFields() {
        const errors = {}
        if (!profileName.text.trim())
            errors.profileName = bridge.system.tr("connections.name_required")
        function validateWholeNumber(fieldName, field, boundaryName) {
            const minimum = controller.numericMinimum(boundaryName)
            const maximum = controller.numericMaximum(boundaryName)
            const raw = field.text.trim()
            const value = Number(raw)
            if (raw.length === 0 || !isFinite(value)
                    || Math.floor(value) !== value
                    || value < minimum || value > maximum)
                errors[fieldName] = bridge.system.trv(
                    "settings.validation.integer_range",
                    {"field": field.label, "minimum": String(minimum), "maximum": String(maximum)}
                )
        }
        validateWholeNumber("contextTokens", contextTokens, "context_window_tokens")
        validateWholeNumber("outputTokens", outputTokens, "max_output_tokens")
        validationErrors = errors
        return Object.keys(errors).length === 0
    }

    function beginSession(item) {
        sessionCounter += 1
        sessionId = "provider-editor-" + sessionCounter
        revision = 0
        setFields(item)
    }

    function setFields(item) {
        loading = true
        validationErrors = ({})
        profileId.text = item.profile_id || ""
        providerId.text = item.provider_id || "custom"
        profileName.text = item.name || ""
        storedApiKey = item.api_key || ""
        apiKey.text = bridge.system.maskSecret(storedApiKey)
        chatEndpoint.text = item.chat_endpoint || ""
        chatModel.text = item.chat_model || ""
        contextTokens.text = String(item.context_window_tokens)
        outputTokens.text = String(item.max_output_tokens)
        openaiBase.text = item.openai_base_url || ""
        anthropicBase.text = item.anthropic_base_url || ""
        executionApi.text = item.execution_api || "openai-completions"
        executionApiChoice.currentIndex = controller.findChoice(
            executionApiChoice.model,
            executionApi.text
        )
        executionModel.text = item.execution_model || ""
        heavyModel.text = item.heavy_model || ""
        balancedModel.text = item.balanced_model || ""
        lightModel.text = item.light_model || ""
        subagentModel.text = item.subagent_model || ""
        effortLevel.text = item.effort_level || ""
        dirty = false
        profileLoadedTimer.restart()
    }

    function scheduleSave() {
        if (loading || providerId.text === "echo")
            return
        revision += 1
        dirty = true
        if (!validateFields()) {
            profileSaveTimer.stop()
            return
        }
        profileSaveTimer.restart()
    }

    function persist() {
        if (loading || !dirty || savePending)
            return true
        if (!validateFields())
            return false
        const payload = profileMap()
        payload["_edit_session_id"] = sessionId
        payload["_edit_revision"] = revision
        if (!bridge.connections.saveProvider(payload))
            return false
        savePending = true
        pendingSaveSessionId = sessionId
        pendingSaveRevision = revision
        dirty = false
        return true
    }

    function retrySave() {
        profileSaveTimer.restart()
    }

    function profileMap() {
        return {
            "profile_id": profileId.text,
            "provider_id": providerId.text || "custom",
            "name": profileName.text.trim(),
            "api_key": storedApiKey.trim(),
            "chat_endpoint": chatEndpoint.text.trim(),
            "chat_model": chatModel.text.trim(),
            "context_window_tokens": parseInt(contextTokens.text),
            "max_output_tokens": parseInt(outputTokens.text),
            "openai_base_url": openaiBase.text.trim(),
            "anthropic_base_url": anthropicBase.text.trim(),
            "execution_api": executionApi.text,
            "execution_model": executionModel.text.trim(),
            "heavy_model": heavyModel.text.trim(),
            "balanced_model": balancedModel.text.trim(),
            "light_model": lightModel.text.trim(),
            "subagent_model": subagentModel.text.trim(),
            "effort_level": effortLevel.text.trim()
        }
    }

    Timer { id: profileSaveTimer; interval: 650; repeat: false; onTriggered: editor.persist() }
    Timer { id: profileLoadedTimer; interval: 0; repeat: false; onTriggered: editor.loading = false }
    Layout.fillWidth: true
    Layout.fillHeight: true
    surfaceColor: "#65111620"

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: 18
        spacing: 12

        ScrollView {
            id: editorScroll
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            Column {
                width: editorScroll.availableWidth
                spacing: 14
                TextField {
                    id: profileId
                    visible: false
                    maximumLength: controller.textMaximum("profile_id")
                }
                TextField {
                    id: providerId
                    visible: false
                    maximumLength: controller.textMaximum("provider_id")
                }
                TextField {
                    id: chatEndpoint
                    visible: false
                    maximumLength: controller.textMaximum("chat_endpoint")
                    onTextChanged: controller.scheduleProfileSave()
                }
                TextField {
                    id: openaiBase
                    visible: false
                    maximumLength: controller.textMaximum("openai_base_url")
                    onTextChanged: controller.scheduleProfileSave()
                }
                TextField {
                    id: anthropicBase
                    visible: false
                    maximumLength: controller.textMaximum("anthropic_base_url")
                    onTextChanged: controller.scheduleProfileSave()
                }
                TextField {
                    id: executionApi
                    visible: false
                    text: "openai-completions"
                    maximumLength: controller.textMaximum("execution_api")
                    onTextChanged: controller.scheduleProfileSave()
                }
                SectionTitle { width: parent.width; title: bridge.system.tr("connections.provider.title"); subtitle: bridge.system.tr("connections.provider.subtitle") }
                LabeledField {
                    id: profileName
                    width: parent.width
                    label: bridge.system.tr("connections.connection_name")
                    readOnly: controller.profileIsReadOnly()
                    errorText: controller.profileValidationError("profileName")
                    field.maximumLength: controller.textMaximum("name")
                    field.onTextChanged: controller.scheduleProfileSave()
                }
                LabeledField {
                    id: apiKey
                    objectName: "apiKeyField"
                    width: parent.width
                    label: bridge.system.tr("connections.api_key")
                    echoMode: field.activeFocus ? TextInput.Password : TextInput.Normal
                    visible: providerId.text !== "echo"
                             && providerId.text !== "ollama"
                    field.maximumLength: controller.textMaximum("api_key")
                    field.onActiveFocusChanged: {
                        if (field.activeFocus) {
                            apiKey.text = controller.storedApiKey
                            field.selectAll()
                        } else {
                            apiKey.text = bridge.system.maskSecret(controller.storedApiKey)
                        }
                    }
                    field.onTextEdited: {
                        controller.storedApiKey = text
                        controller.scheduleProfileSave()
                    }
                }
                Row {
                    width: parent.width; spacing: 12
                    LabeledField {
                        id: chatModel
                        width:(parent.width-12)/2
                        label:bridge.system.tr("connections.chat_model")
                        visible: chatEndpoint.text.length > 0
                        readOnly: controller.profileIsReadOnly()
                        field.maximumLength: controller.textMaximum("chat_model")
                        field.onTextChanged: controller.scheduleProfileSave()
                    }
                    LabeledField {
                        id: executionModel
                        width:(parent.width-12)/2
                        label:bridge.system.tr("connections.execution_model")
                        visible: openaiBase.text.length > 0 || anthropicBase.text.length > 0
                        readOnly: controller.profileIsReadOnly()
                        field.maximumLength: controller.textMaximum("execution_model")
                        field.onTextChanged: controller.scheduleProfileSave()
                    }
                }
                RowLayout {
                    width: parent.width
                    visible: providerId.text === "ollama"
                    spacing: 10
                    PrimaryButton {
                        text: bridge.connections.ollamaDiscoveryBusy
                              ? bridge.system.tr("common.loading")
                              : bridge.system.tr("connections.ollama.discover")
                        subtle: true
                        enabled: !bridge.connections.ollamaDiscoveryBusy
                        onClicked: bridge.connections.discoverOllamaModels(
                                       chatEndpoint.text)
                    }
                    ComboBox {
                        Layout.fillWidth: true
                        visible: bridge.connections.ollamaModels.length > 0
                        model: bridge.connections.ollamaModels
                        onActivated: chatModel.text = currentText
                    }
                }
                Column {
                    width: parent.width; spacing: 10; visible: providerId.text === "custom"
                    SectionTitle { width: parent.width; title: bridge.system.tr("connections.custom.title"); subtitle: bridge.system.tr("connections.custom.subtitle") }
                    LabeledCombo {
                        id: executionApiChoice
                        width: parent.width
                        label: bridge.system.tr("connections.execution_api")
                        model: [
                            {"label": bridge.system.tr("connections.execution_api.completions"), "value": "openai-completions"},
                            {"label": bridge.system.tr("connections.execution_api.responses"), "value": "openai-responses"},
                            {"label": bridge.system.tr("connections.execution_api.anthropic"), "value": "anthropic-messages"}
                        ]
                        combo.textRole: "label"
                        combo.valueRole: "value"
                        combo.onActivated: executionApi.text = currentValue
                    }
                    LabeledField {
                        id: customChatEndpoint
                        width:parent.width
                        label:bridge.system.tr("connections.custom.chat_endpoint")
                        text: chatEndpoint.text
                        field.maximumLength: controller.textMaximum("chat_endpoint")
                        onTextChanged: if (visible) chatEndpoint.text = text
                    }
                    Row {
                        width: parent.width; spacing: 12
                        LabeledField {
                            id: customOpenAiBase
                            width:(parent.width-12)/2
                            label:bridge.system.tr("connections.custom.openai_base")
                            text: openaiBase.text
                            field.maximumLength: controller.textMaximum("openai_base_url")
                            onTextChanged: if (visible) openaiBase.text = text
                        }
                        LabeledField {
                            id: customAnthropicBase
                            width:(parent.width-12)/2
                            label:bridge.system.tr("connections.custom.anthropic_base")
                            text: anthropicBase.text
                            field.maximumLength: controller.textMaximum("anthropic_base_url")
                            onTextChanged: if (visible) anthropicBase.text = text
                        }
                    }
                }
                PrimaryButton {
                    objectName: "connectionAdvancedToggle"
                    text: controller.advancedExpanded
                          ? bridge.system.tr("connections.advanced.hide")
                          : bridge.system.tr("connections.advanced.show")
                    glyph: controller.advancedExpanded ? "\uE70D" : "\uE70E"
                    subtle: true
                    onClicked: controller.advancedExpanded = !controller.advancedExpanded
                }
                Column {
                    width: parent.width
                    spacing: 12
                    visible: controller.advancedExpanded
                    SectionTitle {
                        width: parent.width
                        title: bridge.system.tr("connections.advanced.title")
                        subtitle: bridge.system.tr("connections.advanced.subtitle")
                    }
                    Row {
                        width: parent.width
                        spacing: 12
                        visible: chatEndpoint.text.length > 0
                        LabeledField {
                            id: contextTokens
                            objectName: "contextTokensField"
                            width: (parent.width-12)/2
                            label: bridge.system.tr(
                                "connections.context_window_tokens"
                            )
                            readOnly: controller.profileIsReadOnly()
                            errorText: controller.profileValidationError(
                                "contextTokens"
                            )
                            field.validator: IntValidator {
                                bottom: controller.numericMinimum(
                                    "context_window_tokens"
                                )
                                top: controller.numericMaximum(
                                    "context_window_tokens"
                                )
                            }
                            field.onTextChanged: controller.scheduleProfileSave()
                        }
                        LabeledField {
                            id: outputTokens
                            objectName: "outputTokensField"
                            width: (parent.width-12)/2
                            label: bridge.system.tr(
                                "connections.max_output_tokens"
                            )
                            readOnly: controller.profileIsReadOnly()
                            errorText: controller.profileValidationError(
                                "outputTokens"
                            )
                            field.validator: IntValidator {
                                bottom: controller.numericMinimum(
                                    "max_output_tokens"
                                )
                                top: controller.numericMaximum(
                                    "max_output_tokens"
                                )
                            }
                            field.onTextChanged: controller.scheduleProfileSave()
                        }
                    }
                    Text {
                        width: parent.width
                        visible: anthropicBase.text.length > 0
                        text: bridge.system.tr(
                            "connections.advanced.claude_detail"
                        )
                        color: Theme.textMuted
                        font.family: Theme.font
                        font.pixelSize: 11
                        wrapMode: Text.Wrap
                    }
                    Row {
                        width: parent.width
                        spacing: 12
                        visible: anthropicBase.text.length > 0
                        LabeledField {
                            id: heavyModel
                            width: (parent.width-12)/2
                            label: bridge.system.tr(
                                "connections.heavy_model"
                            )
                            readOnly: controller.profileIsReadOnly()
                            field.maximumLength: controller.textMaximum("heavy_model")
                            field.onTextChanged: controller.scheduleProfileSave()
                        }
                        LabeledField {
                            id: balancedModel
                            width: (parent.width-12)/2
                            label: bridge.system.tr(
                                "connections.balanced_model"
                            )
                            readOnly: controller.profileIsReadOnly()
                            field.maximumLength: controller.textMaximum("balanced_model")
                            field.onTextChanged: controller.scheduleProfileSave()
                        }
                    }
                    Row {
                        width: parent.width
                        spacing: 12
                        visible: anthropicBase.text.length > 0
                        LabeledField {
                            id: lightModel
                            width: (parent.width-12)/2
                            label: bridge.system.tr(
                                "connections.light_model"
                            )
                            readOnly: controller.profileIsReadOnly()
                            field.maximumLength: controller.textMaximum("light_model")
                            field.onTextChanged: controller.scheduleProfileSave()
                        }
                        LabeledField {
                            id: subagentModel
                            width: (parent.width-12)/2
                            label: bridge.system.tr(
                                "connections.subagent_model"
                            )
                            readOnly: controller.profileIsReadOnly()
                            field.maximumLength: controller.textMaximum("subagent_model")
                            field.onTextChanged: controller.scheduleProfileSave()
                        }
                    }
                    LabeledField {
                        id: effortLevel
                        width: parent.width
                        visible: anthropicBase.text.length > 0
                        label: bridge.system.tr(
                            "connections.effort_level"
                        )
                        readOnly: controller.profileIsReadOnly()
                        field.maximumLength: controller.textMaximum("effort_level")
                        field.onTextChanged: controller.scheduleProfileSave()
                    }
                }
                Item { width: 1; height: 74 }
            }
        }

        RowLayout {
            Layout.fillWidth: true
            spacing: 9
            PrimaryButton { text: bridge.system.tr("connections.test_chat"); subtle: true; visible: chatEndpoint.text.length > 0; enabled: !bridge.connections.connectionTestBusy && !controller.profileSavePending; onClicked: bridge.connections.testProvider(controller.profileMap()) }
            PrimaryButton {
                text: bridge.system.tr("connections.delete_connection")
                danger: true
                visible: profileId.text.length > 0 && !profileId.text.startsWith("builtin:")
                enabled: !controller.profileSavePending
                onClicked: {
                    controller.pendingDeleteId = profileId.text
                    controller.pendingDeleteName = profileName.text
                    editor.deleteRequested()
                }
            }
            Item { Layout.fillWidth: true }
            PrimaryButton { text: bridge.system.tr("common.close"); subtle: true; onClicked: controller.closeRequested() }
        }
    }
}
