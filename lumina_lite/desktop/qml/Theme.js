.pragma library

var bg0 = "#0B0D14"
var bg1 = "#111521"
var panel = "#E6141824"
var panelStrong = "#F01A1F2D"
var panelSoft = "#B51C2231"
var border = "#24FFFFFF"
var borderStrong = "#3AFFFFFF"
var text = "#F5F2F7"
var textMuted = "#A8A4B2"
var textFaint = "#716E7D"
var accent = "#E8799A"
var accentStrong = "#F05B86"
var lavender = "#A99AF8"
var gold = "#E4C98C"
var mint = "#76D5BF"
var danger = "#F47B83"
var warning = "#E9B96E"
var shadow = "#80000000"

var radiusSmall = 10
var radius = 16
var radiusLarge = 24
var radiusHero = 32

var font = "Microsoft YaHei UI"
var iconFont = "Segoe Fluent Icons"

function statusColor(kind) {
    if (kind === "error") return danger
    if (kind === "thinking" || kind === "agent" || kind === "stopping") return lavender
    if (kind === "listening") return accent
    if (kind === "speaking" || kind === "memory") return mint
    return textMuted
}

function roleColor(role) {
    if (role === "user") return lavender
    if (role === "system") return danger
    if (role === "agent_plan") return mint
    if (role === "agent_boundary") return gold
    return accent
}
