import QtQuick
import QtQuick.Layouts
import "../Theme.js" as Theme

Surface {
    id: root
    property var status: ({})
    property bool compact: false
    property string uiLanguage: bridge.system.language
    signal loginRequested()
    signal cancelRequested()
    signal refreshRequested()
    signal detailsRequested()

    readonly property string detailText: status.reasonText || ""
    readonly property color phaseColor: status.authenticated
                                        ? Theme.mint
                                        : (status.phase === "error" || status.phase === "unavailable"
                                           ? Theme.gold
                                           : Theme.accent)
    Accessible.name: tr("connections.account_login.title")
    Accessible.description: status.phaseText || ""
    Accessible.role: Accessible.Grouping

    function focusFirstAction() {
        const candidates = root.compact
                           ? [compactLogin, compactDetails, compactCancel, compactRefresh]
                           : [fullLogin, fullCancel, fullRefresh]
        for (let index = 0; index < candidates.length; ++index) {
            if (candidates[index].visible && candidates[index].enabled) {
                candidates[index].forceActiveFocus()
                return true
            }
        }
        return false
    }

    function tr(key) {
        if (root.uiLanguage === "__never__")
            return key
        return bridge.system.tr(key)
    }

    function trv(key, values) {
        if (root.uiLanguage === "__never__")
            return key
        return bridge.system.trv(key, values)
    }

    implicitHeight: compact ? 66 : fullBody.implicitHeight + 28
    height: implicitHeight
    surfaceColor: status.authenticated ? "#1648C9A9" : "#161F2430"

    RowLayout {
        anchors.fill: parent
        anchors.margins: 12
        spacing: 10
        visible: root.compact

        Text {
            text: "\uE77B"
            color: root.phaseColor
            font.family: Theme.iconFont
            font.pixelSize: 17
            Layout.alignment: Qt.AlignVCenter
        }
        ColumnLayout {
            Layout.fillWidth: true
            spacing: 2
            Text {
                Layout.fillWidth: true
                text: root.tr("connections.account_login.title")
                color: Theme.text
                font.family: Theme.font
                font.pixelSize: 12
                font.weight: Font.DemiBold
                elide: Text.ElideRight
            }
            Text {
                Layout.fillWidth: true
                text: root.detailText || root.status.phaseText || ""
                color: Theme.textMuted
                font.family: Theme.font
                font.pixelSize: 10
                elide: Text.ElideMiddle
            }
        }
        PrimaryButton {
            id: compactLogin
            visible: root.status.canLogin
            text: root.tr("connections.account_login.login")
            Accessible.description: root.status.phaseText || ""
            onClicked: root.loginRequested()
        }
        PrimaryButton {
            id: compactDetails
            visible: root.status.needsUserAction
            text: root.tr("connections.account_login.view")
            Accessible.description: root.status.phaseText || ""
            onClicked: root.detailsRequested()
        }
        PrimaryButton {
            id: compactCancel
            visible: root.status.canCancel
            danger: true
            text: root.tr("connections.account_login.cancel")
            Accessible.description: root.status.phaseText || ""
            onClicked: root.cancelRequested()
        }
        PrimaryButton {
            id: compactRefresh
            visible: !root.status.active
                     && !root.status.canLogin
                     && !root.status.authenticated
            subtle: true
            text: root.tr("connections.account_login.refresh")
            Accessible.description: root.status.phaseText || ""
            onClicked: root.refreshRequested()
        }
    }

    Column {
        id: fullBody
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.margins: 14
        spacing: 9
        visible: !root.compact

        Row {
            width: parent.width
            spacing: 10
            Text {
                width: parent.width - phaseLabel.width - 10
                text: root.tr("connections.account_login.title")
                color: Theme.text
                font.family: Theme.font
                font.pixelSize: 14
                font.weight: Font.DemiBold
                elide: Text.ElideRight
            }
            Text {
                id: phaseLabel
                text: root.status.phaseText || ""
                color: root.phaseColor
                font.family: Theme.font
                font.pixelSize: 11
            }
        }
        Text {
            width: parent.width
            text: root.tr("connections.account_login.description")
            color: Theme.textMuted
            font.family: Theme.font
            font.pixelSize: 11
            wrapMode: Text.Wrap
            lineHeight: 1.2
        }
        Text {
            width: parent.width
            visible: root.detailText.length > 0
            text: root.detailText
            color: Theme.textMuted
            font.family: Theme.font
            font.pixelSize: 10
            wrapMode: Text.Wrap
        }
        Text {
            width: parent.width
            visible: (root.status.technicalDetail || "").length > 0
            text: root.trv(
                      "connections.account_login.technical_detail",
                      {"detail": root.status.technicalDetail || ""}
                  )
            color: Theme.textFaint
            font.family: Theme.monoFont
            font.pixelSize: 9
            wrapMode: Text.Wrap
            maximumLineCount: 4
            elide: Text.ElideRight
        }
        Text {
            width: parent.width
            visible: root.status.needsUserAction
            text: root.tr("connections.account_login.waiting_help")
            color: Theme.accent
            font.family: Theme.font
            font.pixelSize: 11
            wrapMode: Text.Wrap
        }
        Column {
            width: parent.width
            spacing: 6
            visible: root.status.needsUserAction
                     && (root.status.verificationUrl || "").length > 0
            FormLabel {
                text: root.tr("connections.account_login.verification_url")
            }
            RowLayout {
                width: parent.width
                spacing: 8
                Field {
                    Layout.fillWidth: true
                    text: root.status.verificationUrl || ""
                    label: root.tr("connections.account_login.verification_url")
                    readOnly: true
                    selectByMouse: true
                }
                PrimaryButton {
                    text: root.tr("connections.account_login.copy_url")
                    subtle: true
                    onClicked: bridge.system.copyText(root.status.verificationUrl || "")
                }
            }
        }
        Column {
            width: parent.width
            spacing: 6
            visible: root.status.needsUserAction
                     && (root.status.userCode || "").length > 0
            FormLabel {
                text: root.tr("connections.account_login.user_code")
            }
            RowLayout {
                width: parent.width
                spacing: 8
                Field {
                    Layout.fillWidth: true
                    text: root.status.userCode || ""
                    label: root.tr("connections.account_login.user_code")
                    readOnly: true
                    selectByMouse: true
                    font.family: Theme.monoFont
                    font.letterSpacing: 1.5
                }
                PrimaryButton {
                    text: root.tr("connections.account_login.copy_code")
                    subtle: true
                    onClicked: bridge.system.copyText(root.status.userCode || "")
                }
            }
        }
        Text {
            width: parent.width
            visible: (root.status.dedicatedHome || "").length > 0
            text: root.trv(
                      "connections.account_login.dedicated_home",
                      {"path": root.status.dedicatedHome || ""}
                  )
            color: Theme.textFaint
            font.family: Theme.monoFont
            font.pixelSize: 9
            elide: Text.ElideMiddle
        }
        Flow {
            width: parent.width
            spacing: 8
            PrimaryButton {
                id: fullLogin
                visible: root.status.canLogin
                text: root.tr("connections.account_login.login")
                Accessible.description: root.status.phaseText || ""
                onClicked: root.loginRequested()
            }
            PrimaryButton {
                id: fullCancel
                visible: root.status.canCancel
                danger: true
                text: root.tr("connections.account_login.cancel")
                Accessible.description: root.status.phaseText || ""
                onClicked: root.cancelRequested()
            }
            PrimaryButton {
                id: fullRefresh
                visible: !root.status.active
                         && !root.status.canLogin
                subtle: true
                text: root.tr("connections.account_login.refresh")
                Accessible.description: root.status.phaseText || ""
                onClicked: root.refreshRequested()
            }
        }
    }
}
