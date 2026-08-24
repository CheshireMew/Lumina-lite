import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../Theme.js" as Theme
import "../components"

OverlayShell {
    id: root
    objectName: "connectionsView"
    title: I18n.tr("connections.title")
    subtitle: I18n.tr("connections.subtitle")
    statusText: bridge.configuration.deferred
                ? I18n.tr("settings.changes_deferred.status") : ""
    glyph: "\uE968"
    property var routingState: bridge.connections.routingViewState
    property var snapshot: routingState.snapshot || ({})
    property var items: routingState.items || []
    property var chatChoices: routingState.chatChoices || []
    property var executionChoices: routingState.executionChoices || []
    property var cliChoices: routingState.cliChoices || []
    property var authChoices: routingState.authChoices || []
    property var accountStatus: bridge.connections.agentAccountStatus
    property var extensionStatus: bridge.connections.agentExtensionStatus
    property alias chatAssignment: routingPanel.chatAssignmentControl
    property alias executionCli: routingPanel.executionCliControl
    property alias authMode: routingPanel.authModeControl
    property alias executionAssignment: routingPanel.executionAssignmentControl
    property alias profileList: profileSidebar.profileListControl
    property alias profileId: profileEditor.profileIdField
    property alias providerId: profileEditor.providerIdField
    property alias chatEndpoint: profileEditor.chatEndpointField
    property alias openaiBase: profileEditor.openaiBaseField
    property alias anthropicBase: profileEditor.anthropicBaseField
    property alias executionApi: profileEditor.executionApiField
    property alias profileName: profileEditor.profileNameField
    property alias apiKey: profileEditor.apiKeyField
    property alias chatModel: profileEditor.chatModelField
    property alias executionModel: profileEditor.executionModelField
    property alias executionApiChoice: profileEditor.executionApiChoiceControl
    property alias contextTokens: profileEditor.contextTokensField
    property alias outputTokens: profileEditor.outputTokensField
    property alias heavyModel: profileEditor.heavyModelField
    property alias balancedModel: profileEditor.balancedModelField
    property alias lightModel: profileEditor.lightModelField
    property alias subagentModel: profileEditor.subagentModelField
    property alias effortLevel: profileEditor.effortLevelField
    property int selectedIndex: 0
    property string pendingInstallCli: ""
    property string routingChatProfileId: routingState.chatProfileId || ""
    property string routingCliId: routingState.cliId || "lumina_cli"
    property string routingAuthMode: routingState.authMode || "api"
    property string routingExecutionProfileId: routingState.executionProfileId || ""
    property bool loadingRouting: true
    property alias loadingProfile: profileEditor.loading
    property alias profileDirty: profileEditor.dirty
    property alias profileSavePending: profileEditor.savePending
    property alias storedApiKey: profileEditor.storedApiKey
    property alias editSessionId: profileEditor.sessionId
    property alias editRevision: profileEditor.revision
    property string pendingDeleteId: ""
    property string pendingDeleteName: ""
    property alias advancedExpanded: profileEditor.advancedExpanded
    property alias profileValidationErrors: profileEditor.validationErrors

    function findChoice(model, value) {
        for (let i = 0; i < model.length; ++i) if (model[i].value === value) return i
        return 0
    }

    function selectedCliInfo() {
        return routingState.selectedCli || ({"name":I18n.tr("connections.execution_cli"),"installed":false,"probing":true,"install_available":false,"resolved_path":""})
    }

    function profileIsReadOnly() {
        return profileEditor.isReadOnly()
    }

    function textMaximum(fieldName) {
        const boundaries = snapshot.boundaries || {}
        const text = boundaries.text || {}
        const boundary = text[fieldName] || {}
        return boundary.maxCharacters === undefined
               ? 0 : Number(boundary.maxCharacters)
    }

    function numericMinimum(fieldName) {
        const boundaries = snapshot.boundaries || {}
        const numeric = boundaries.numeric || {}
        const boundary = numeric[fieldName] || {}
        return boundary.minimum === undefined ? 0 : Number(boundary.minimum)
    }

    function numericMaximum(fieldName) {
        const boundaries = snapshot.boundaries || {}
        const numeric = boundaries.numeric || {}
        const boundary = numeric[fieldName] || {}
        return boundary.maximum === undefined ? 0 : Number(boundary.maximum)
    }

    function profileValidationError(fieldName) {
        return profileEditor.validationError(fieldName)
    }

    function validateProfileFields() {
        return profileEditor.validateFields()
    }

    function cliStatusText() {
        const cli = selectedCliInfo()
        if (cli.probing)
            return I18n.trv("connections.cli.probing", {"name": cli.name})
        if (cli.installed) {
            if (cli.bundled) return I18n.trv("connections.cli.bundled", {"name": cli.name})
            return I18n.trv("connections.cli.detected", {"name": cli.name, "version": cli.version ? " · " + cli.version : ""})
        }
        return I18n.trv("connections.cli.missing", {"name": cli.name})
    }

    function extensionStatusText() {
        const status = extensionStatus || {}
        if (status.loading)
            return I18n.tr("connections.extensions.loading")
        if (!status.supported)
            return I18n.tr("connections.extensions.unsupported")
        if (!status.verified)
            return I18n.tr("connections.extensions.unverified")
        const resources = status.runtime_resources || {}
        return I18n.trv(
            "connections.extensions.verified",
            {
                "enabled": String(status.enabled || 0),
                "staged": String(status.staged || 0),
                "resources": String((resources.skills || 0)
                                    + (resources.prompts || 0)
                                    + (resources.themes || 0))
            }
        )
    }

    function beginAccountLogin() {
        accountLoginDialog.open()
        bridge.connections.loginAgentAccount()
    }

    function applyRoutingSelections() {
        chatAssignment.currentIndex = findChoice(chatChoices, routingChatProfileId)
        executionCli.currentIndex = findChoice(cliChoices, routingCliId)
        authMode.currentIndex = findChoice(authChoices, routingAuthMode)
        executionAssignment.currentIndex = findChoice(executionChoices, routingExecutionProfileId)
    }

    function refreshExecutionOptions(preferredAuth, preferredProfile) {
        bridge.connections.updateRoutingDraft({
            "cli_id": routingCliId,
            "auth_mode": preferredAuth || routingAuthMode,
            "execution_profile_id": preferredProfile || routingExecutionProfileId
        })
        routingSelectionTimer.restart()
    }

    function updateRouting(values) {
        bridge.connections.updateRoutingDraft(values)
        routingSelectionTimer.restart()
    }

    function load(selectId) {
        loadingRouting = true
        bridge.connections.reloadConnectionView(false)
        routingSelectionTimer.restart()
        let target = 0
        const preferredId = selectId || routingChatProfileId || routingExecutionProfileId
        if (preferredId) for (let i = 0; i < items.length; ++i) if (items[i].profile_id === preferredId) target = i
        selectedIndex = target
        profileList.currentIndex = target
        beginProfileSession(items[target] || {})
        bridge.connections.refreshAgentExtensions()
        routingLoadedTimer.restart()
    }

    function beginProfileSession(item) {
        profileEditor.beginSession(item)
    }

    function setFields(item) {
        profileEditor.setFields(item)
    }

    function saveRouting() {
        if (loadingRouting)
            return false
        return bridge.connections.saveRoutingDraft()
    }

    function scheduleProfileSave() {
        profileEditor.scheduleSave()
    }

    function persistProfile() {
        return profileEditor.persist()
    }

    function profileMap() {
        return profileEditor.profileMap()
    }

    Timer { id: routingSelectionTimer; interval: 0; repeat: false; onTriggered: root.applyRoutingSelections() }
    Timer { id: routingLoadedTimer; interval: 0; repeat: false; onTriggered: root.loadingRouting = false }
    Timer { id: accountFocusTimer; interval: 0; repeat: false; onTriggered: accountLoginCard.focusFirstAction() }
    Timer { id: routingSaveTimer; interval: 0; repeat: false; onTriggered: root.saveRouting() }
    Component.onCompleted: load("")
    onCloseRequested: bridge.connections.flushProviderDraft()
    Connections {
        target: bridge.connections
        function onOptionsChanged() { root.refreshCatalogs() }
        function onRoutingViewChanged() { routingSelectionTimer.restart() }
        function onProviderSaveFinished(requestId, revision, sourceProfileId, ok, savedId, error) {
            if (requestId !== bridge.connections.providerDraftSessionId)
                return
            if (!ok)
                return
            if (requestId === root.editSessionId) {
                root.loadingProfile = true
                profileId.text = savedId
                if (!apiKey.field.activeFocus)
                    apiKey.text = bridge.system.maskSecret(root.storedApiKey)
                root.loadingProfile = false
            }
            root.refreshCatalogs()
        }
        function onProviderDeleteFinished(ok, profileId, error) {
            if (ok)
                root.load("")
        }
    }

    function refreshCatalogs() {
        bridge.connections.reloadConnectionView(true)
        routingSelectionTimer.restart()
    }

    contentItem: [
        Dialog {
            id: installDialog
            parent: Overlay.overlay
            anchors.centerIn: parent
            width: 420
            modal: true
            title: I18n.tr("connections.install_cli.title")
            standardButtons: Dialog.Ok | Dialog.Cancel
            onAccepted: bridge.connections.installCli(root.pendingInstallCli)
            contentItem: Text {
                text: I18n.trv("connections.install_cli.detail", {"name": root.selectedCliInfo().name || I18n.tr("connections.selected_cli")})
                color: Theme.text
                font.family: Theme.font
                font.pixelSize: 13
                wrapMode: Text.Wrap
                width: 380
            }
        },
        Dialog {
            id: deleteDialog
            parent: Overlay.overlay
            anchors.centerIn: parent
            width: 440
            modal: true
            title: I18n.tr("connections.delete_connection")
            standardButtons: Dialog.Ok | Dialog.Cancel
            onAccepted: bridge.connections.deleteProvider(root.pendingDeleteId)
            contentItem: Text {
                width: 400
                text: I18n.trv("connections.delete_connection_confirm", {"name": root.pendingDeleteName})
                color: Theme.text
                font.family: Theme.font
                font.pixelSize: 13
                wrapMode: Text.Wrap
            }
        },
        Dialog {
            id: accountLoginDialog
            parent: Overlay.overlay
            anchors.centerIn: parent
            width: Math.min(620, parent.width - 40)
            height: Math.min(540, parent.height - 40)
            modal: true
            title: I18n.tr("connections.account_login.title")
            standardButtons: Dialog.Close
            onOpened: accountFocusTimer.restart()
            contentItem: ScrollView {
                id: accountLoginScroll
                clip: true
                contentWidth: availableWidth
                AgentAccountCard {
                    id: accountLoginCard
                    width: accountLoginScroll.availableWidth
                    status: root.accountStatus
                    onLoginRequested: root.beginAccountLogin()
                    onCancelRequested: bridge.connections.cancelAgentAccountLogin()
                    onRefreshRequested: bridge.connections.refreshAgentAccountStatus()
                }
            }
        },
        ColumnLayout {
            anchors.fill: parent
            anchors.margins: 18
            spacing: 16

            ConnectionsRoutingPanel {
                id: routingPanel
                Layout.fillWidth: true
                controller: root
                onInstallRequested: installDialog.open()
                onAccountDetailsRequested: accountLoginDialog.open()
            }

            RowLayout {
                Layout.fillWidth: true
                Layout.fillHeight: true
                spacing: 16

            ConnectionsProfileList {
                id: profileSidebar
                controller: root
            }

            ConnectionsProfileEditor {
                id: profileEditor
                controller: root
                onDeleteRequested: deleteDialog.open()
            }
            }
        }
    ]

    Connections {
        target: bridge.connections
        function onCliInstallFinished(cliId, ok, message) {
            if (ok && cliId === root.routingCliId)
                root.refreshCatalogs()
        }
    }
}
