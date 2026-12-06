import QtQuick
import QtQuick.Layouts
import QtQuick.Controls as QQC2
import org.kde.plasma.components as PlasmaComponents
import org.kde.kirigami as Kirigami
import "UsageLogic.js" as Logic

// Usage statistics, burn-rate metrics, trend chart, and depletion probability forecast.
ColumnLayout {
    id: panel

    required property var providers
    property real availableWidth: width
    property string selectedKey: ""

    // Flatten all windows across visible providers (Antigravity & Claude).
    readonly property var entries: {
        const list = []
        const multipleProviders = (panel.providers || []).length > 1
        for (const provider of panel.providers || []) {
            for (const w of provider.windows || []) {
                const title = root.metricTitle(provider.provider_id, w.kind)
                const label = multipleProviders
                    ? (provider.provider_id === "claude" ? i18n("Claude Code · %1", title) : title)
                    : title
                list.push({
                    key: provider.provider_id + ":" + w.kind,
                    providerId: provider.provider_id,
                    providerName: provider.display_name,
                    label: label,
                    window: w,
                    analytics: w.analytics || null
                })
            }
        }
        return list
    }

    // Pick user's chosen entry, or default to the highest-risk active window.
    readonly property var currentEntry: {
        if (panel.entries.length === 0)
            return null
        if (panel.selectedKey !== "") {
            for (const item of panel.entries) {
                if (item.key === panel.selectedKey)
                    return item
            }
        }
        let best = panel.entries[0]
        let bestScore = -1
        for (const item of panel.entries) {
            const a = item.analytics
            const prob = a ? Number(a.depletion_probability || 0) : 0
            // Prefer active at-risk windows over already-depleted 100% ones when auto-selecting
            const score = (a && a.risk_level === "depleted") ? 50 : prob
            if (score > bestScore) {
                bestScore = score
                best = item
            }
        }
        return best
    }

    readonly property var analytics: panel.currentEntry ? panel.currentEntry.analytics : null
    readonly property var currentWindow: panel.currentEntry ? panel.currentEntry.window : null
    readonly property int probability: panel.analytics ? Number(panel.analytics.depletion_probability || 0) : 0
    readonly property string riskLevel: panel.analytics ? String(panel.analytics.risk_level || "low") : "low"
    readonly property real projUsed: panel.analytics
        ? Number(panel.analytics.projected_used_clamped !== undefined
            ? panel.analytics.projected_used_clamped
            : Math.min(100, Number(panel.analytics.projected_used_at_reset || 0)))
        : 0
    readonly property real projLowUsed: panel.analytics
        ? Number(panel.analytics.projected_used_low !== undefined
            ? panel.analytics.projected_used_low : panel.projUsed)
        : 0
    readonly property real projHighUsed: panel.analytics
        ? Number(panel.analytics.projected_used_high !== undefined
            ? panel.analytics.projected_used_high : panel.projUsed)
        : 0
    readonly property real shownProj: Logic.displayedPercent(panel.projUsed, root.usageMode)
    readonly property real shownRangeMin: root.usageMode === "used"
        ? panel.projLowUsed : Logic.displayedPercent(panel.projHighUsed, "remaining")
    readonly property real shownRangeMax: root.usageMode === "used"
        ? panel.projHighUsed : Logic.displayedPercent(panel.projLowUsed, "remaining")

    visible: panel.entries.length > 0
    spacing: Kirigami.Units.smallSpacing

    function riskColor(level) {
        if (level === "depleted" || level === "high")
            return Kirigami.Theme.negativeTextColor
        if (level === "moderate")
            return Kirigami.Theme.neutralTextColor
        return Kirigami.Theme.positiveTextColor
    }

    function formatRate(value) {
        if (value === null || value === undefined || !isFinite(Number(value)))
            return "—"
        const num = Number(value)
        const decimals = num >= 10 ? 0 : 1
        return i18nc("@label burn rate per hour", "%1%/h",
            num.toLocaleString(Qt.locale(), "f", decimals))
    }

    function etaText() {
        const a = panel.analytics
        const w = panel.currentWindow
        if (!a || !w)
            return ""
        const resetMs = Date.parse(w.resets_at)
        if (a.risk_level === "depleted") {
            const left = isFinite(resetMs) ? root.countdownText(resetMs) : ""
            return left
                ? i18nc("@info depleted reset", "Out of usage · resets in %1", left)
                : i18nc("@info depleted", "Out of usage")
        }
        const exhaustMs = Date.parse(a.estimated_exhaustion_at)
        if (a.exhausts_before_reset && isFinite(exhaustMs)) {
            const left = root.countdownText(exhaustMs)
            const clockTime = Qt.formatTime(new Date(exhaustMs), Qt.locale().timeFormat(Locale.ShortFormat))
            return left
                ? i18nc("@info likely run out", "Likely out in ~%1 (%2)", left, clockTime)
                : i18nc("@info likely run out soon", "Likely out very soon")
        }
        if (isFinite(exhaustMs) && Number(a.burn_rate_per_hour || 0) > 0.05) {
            const left = root.countdownText(exhaustMs)
            return left
                ? i18nc("@info safe pace with eta", "At current pace: ~%1 (safe until reset)", left)
                : i18nc("@info safe pace", "On track to last until reset")
        }
        return i18nc("@info safe pace idle", "On track to last until reset")
    }

    // Section Header
    RowLayout {
        Layout.fillWidth: true
        spacing: Kirigami.Units.smallSpacing

        Kirigami.Icon {
            source: "view-statistics"
            Layout.preferredWidth: Kirigami.Units.iconSizes.smallMedium
            Layout.preferredHeight: Kirigami.Units.iconSizes.smallMedium
            isMask: true
            color: Kirigami.Theme.textColor
        }
        Kirigami.Heading {
            Layout.fillWidth: true
            level: 4
            text: i18n("Usage Statistics & Forecast")
            elide: Text.ElideRight
        }
        PlasmaComponents.Label {
            visible: !!panel.analytics && panel.analytics.confidence === "learning"
            text: i18nc("@info history status", "Learning pace…")
            font: Kirigami.Theme.smallFont
            opacity: 0.6
        }
    }

    // Metric Selector Pills
    Flow {
        Layout.fillWidth: true
        spacing: Kirigami.Units.smallSpacing / 2

        Repeater {
            model: panel.entries

            delegate: Rectangle {
                id: pill
                required property var modelData
                readonly property bool selected: panel.currentEntry
                    && panel.currentEntry.key === pill.modelData.key
                readonly property string pillRisk: pill.modelData.analytics
                    ? String(pill.modelData.analytics.risk_level || "low") : "low"

                implicitWidth: pillRow.implicitWidth + Kirigami.Units.largeSpacing
                implicitHeight: pillRow.implicitHeight + Kirigami.Units.smallSpacing
                radius: height / 2
                color: pill.selected
                    ? Qt.rgba(Kirigami.Theme.highlightColor.r, Kirigami.Theme.highlightColor.g, Kirigami.Theme.highlightColor.b, 0.28)
                    : Qt.rgba(Kirigami.Theme.textColor.r, Kirigami.Theme.textColor.g, Kirigami.Theme.textColor.b, 0.06)
                border.width: 1
                border.color: pill.selected
                    ? Qt.rgba(Kirigami.Theme.highlightColor.r, Kirigami.Theme.highlightColor.g, Kirigami.Theme.highlightColor.b, 0.7)
                    : Qt.rgba(Kirigami.Theme.textColor.r, Kirigami.Theme.textColor.g, Kirigami.Theme.textColor.b, 0.1)

                RowLayout {
                    id: pillRow
                    anchors.centerIn: parent
                    spacing: Kirigami.Units.smallSpacing / 2

                    Rectangle {
                        width: 6
                        height: 6
                        radius: 3
                        color: panel.riskColor(pill.pillRisk)
                    }
                    PlasmaComponents.Label {
                        text: pill.modelData.label
                        font.pointSize: Kirigami.Theme.smallFont.pointSize
                        font.bold: pill.selected
                        opacity: pill.selected ? 1.0 : 0.78
                    }
                }

                MouseArea {
                    anchors.fill: parent
                    cursorShape: Qt.PointingHandCursor
                    onClicked: panel.selectedKey = pill.modelData.key
                }
            }
        }
    }

    // Depletion Probability & Run-Out Forecast Card
    Rectangle {
        Layout.fillWidth: true
        implicitHeight: probContent.implicitHeight + Kirigami.Units.largeSpacing * 2
        radius: Kirigami.Units.cornerRadius
        color: Qt.rgba(Kirigami.Theme.textColor.r, Kirigami.Theme.textColor.g, Kirigami.Theme.textColor.b, 0.05)

        ColumnLayout {
            id: probContent
            anchors {
                left: parent.left
                right: parent.right
                top: parent.top
                margins: Kirigami.Units.largeSpacing
            }
            spacing: Kirigami.Units.smallSpacing

            // Primary ETA Headline
            RowLayout {
                Layout.fillWidth: true
                spacing: Kirigami.Units.smallSpacing

                Kirigami.Icon {
                    source: "chronometer"
                    Layout.preferredWidth: Kirigami.Units.iconSizes.smallMedium
                    Layout.preferredHeight: Kirigami.Units.iconSizes.smallMedium
                    isMask: true
                    color: panel.riskLevel === "low" ? Kirigami.Theme.textColor : panel.riskColor(panel.riskLevel)
                    opacity: panel.riskLevel === "low" ? 0.85 : 1.0
                }
                PlasmaComponents.Label {
                    Layout.fillWidth: true
                    text: panel.etaText()
                    font.bold: true
                    color: panel.riskLevel === "low" ? Kirigami.Theme.textColor : panel.riskColor(panel.riskLevel)
                    elide: Text.ElideRight
                }
            }

            // Projected Usage at Reset Bar (with likely range band)
            Item {
                Layout.fillWidth: true
                implicitHeight: Math.max(Math.round(Kirigami.Units.gridUnit * 0.35), 5)

                Rectangle {
                    anchors.fill: parent
                    radius: height / 2
                    color: Qt.rgba(Kirigami.Theme.textColor.r, Kirigami.Theme.textColor.g, Kirigami.Theme.textColor.b, 0.12)
                }
                // Likely range band [min, max]
                Rectangle {
                    x: parent.width * Math.max(0, Math.min(1, panel.shownRangeMin / 100))
                    width: Math.max(0, parent.width * Math.max(0, Math.min(1, (panel.shownRangeMax - panel.shownRangeMin) / 100)))
                    anchors.top: parent.top
                    anchors.bottom: parent.bottom
                    radius: height / 2
                    color: Qt.rgba(
                        panel.riskColor(panel.riskLevel).r,
                        panel.riskColor(panel.riskLevel).g,
                        panel.riskColor(panel.riskLevel).b,
                        0.32
                    )
                }
                Rectangle {
                    anchors {
                        left: parent.left
                        top: parent.top
                        bottom: parent.bottom
                    }
                    width: parent.width * Math.max(0, Math.min(1, panel.shownProj / 100))
                    radius: height / 2
                    color: panel.riskColor(panel.riskLevel)
                    Behavior on width {
                        NumberAnimation {
                            duration: Kirigami.Units.longDuration
                            easing.type: Easing.OutCubic
                        }
                    }
                }
            }

            // Projected Usage at Reset Value & Likely Range
            RowLayout {
                Layout.fillWidth: true
                spacing: Kirigami.Units.smallSpacing

                PlasmaComponents.Label {
                    Layout.fillWidth: true
                    text: root.usageMode === "used"
                        ? i18nc("@label", "Est. usage at reset")
                        : i18nc("@label", "Est. left at reset")
                    font: Kirigami.Theme.smallFont
                    opacity: 0.7
                    elide: Text.ElideRight
                }
                PlasmaComponents.Label {
                    text: {
                        const mainVal = Math.round(panel.shownProj)
                        const lo = Math.round(panel.shownRangeMin)
                        const hi = Math.round(panel.shownRangeMax)
                        const unit = root.usageMode === "used"
                            ? i18nc("@label quota used", "used")
                            : i18nc("@label quota left", "left")
                        if (hi - lo >= 2)
                            return i18nc("@info projected with range", "%1% %2 (%3%–%4%)", mainVal, unit, lo, hi)
                        return i18nc("@info projected exact", "%1% %2", mainVal, unit)
                    }
                    font.pointSize: Kirigami.Theme.smallFont.pointSize
                    font.bold: true
                    font.features: ({ "tnum": 1 })
                    color: panel.riskColor(panel.riskLevel)
                }
            }
        }
    }

    // Compact Statistics Row (Burn Rate, Safe Pace)
    GridLayout {
        Layout.fillWidth: true
        columns: 2
        columnSpacing: Kirigami.Units.smallSpacing
        rowSpacing: Kirigami.Units.smallSpacing

        // Tile 1: Burn Rate
        Rectangle {
            Layout.fillWidth: true
            implicitHeight: burnCol.implicitHeight + Kirigami.Units.smallSpacing * 2
            radius: Kirigami.Units.cornerRadius
            color: Qt.rgba(Kirigami.Theme.textColor.r, Kirigami.Theme.textColor.g, Kirigami.Theme.textColor.b, 0.05)

            ColumnLayout {
                id: burnCol
                anchors {
                    left: parent.left
                    right: parent.right
                    verticalCenter: parent.verticalCenter
                    margins: Kirigami.Units.smallSpacing
                }
                spacing: 2

                PlasmaComponents.Label {
                    Layout.fillWidth: true
                    text: i18nc("@label", "Burn Rate")
                    font: Kirigami.Theme.smallFont
                    opacity: 0.65
                    elide: Text.ElideRight
                }
                PlasmaComponents.Label {
                    Layout.fillWidth: true
                    text: panel.formatRate(panel.analytics ? panel.analytics.burn_rate_per_hour : null)
                    font.bold: true
                    font.features: ({ "tnum": 1 })
                    elide: Text.ElideRight
                }
            }
        }

        // Tile 2: Safe Pace
        Rectangle {
            Layout.fillWidth: true
            implicitHeight: safeCol.implicitHeight + Kirigami.Units.smallSpacing * 2
            radius: Kirigami.Units.cornerRadius
            color: Qt.rgba(Kirigami.Theme.textColor.r, Kirigami.Theme.textColor.g, Kirigami.Theme.textColor.b, 0.05)

            ColumnLayout {
                id: safeCol
                anchors {
                    left: parent.left
                    right: parent.right
                    verticalCenter: parent.verticalCenter
                    margins: Kirigami.Units.smallSpacing
                }
                spacing: 2

                PlasmaComponents.Label {
                    Layout.fillWidth: true
                    text: i18nc("@label", "Safe Pace")
                    font: Kirigami.Theme.smallFont
                    opacity: 0.65
                    elide: Text.ElideRight
                }
                PlasmaComponents.Label {
                    Layout.fillWidth: true
                    text: panel.formatRate(panel.analytics ? panel.analytics.safe_pace_per_hour : null)
                    font.bold: true
                    font.features: ({ "tnum": 1 })
                    elide: Text.ElideRight
                }
            }
        }
    }

    // Usage Trend & Projection Sparkline Chart
    Rectangle {
        Layout.fillWidth: true
        implicitHeight: chartLayout.implicitHeight + Kirigami.Units.smallSpacing * 2
        radius: Kirigami.Units.cornerRadius
        color: Qt.rgba(Kirigami.Theme.textColor.r, Kirigami.Theme.textColor.g, Kirigami.Theme.textColor.b, 0.05)

        ColumnLayout {
            id: chartLayout
            anchors {
                left: parent.left
                right: parent.right
                top: parent.top
                margins: Kirigami.Units.smallSpacing
            }
            spacing: 4

            RowLayout {
                Layout.fillWidth: true

                PlasmaComponents.Label {
                    Layout.fillWidth: true
                    text: i18nc("@label chart title", "Usage Trend & Projection")
                    font: Kirigami.Theme.smallFont
                    opacity: 0.7
                    elide: Text.ElideRight
                }
                PlasmaComponents.Label {
                    text: {
                        const count = panel.analytics ? Number(panel.analytics.sample_count || 0) : 0
                        return count > 0
                            ? i18ncp("@info sample count", "%1 reading", "%1 readings", count)
                            : i18nc("@info initial sample", "Live snapshot")
                    }
                    font: Kirigami.Theme.smallFont
                    opacity: 0.55
                }
            }

            Canvas {
                id: trendCanvas
                Layout.fillWidth: true
                implicitHeight: Math.round(Kirigami.Units.gridUnit * 4.2)

                readonly property var points: panel.analytics && panel.analytics.history_points
                    ? panel.analytics.history_points : []
                readonly property color lineColor: panel.riskColor(panel.riskLevel)
                readonly property color fgColor: Kirigami.Theme.textColor
                readonly property real projectedVal: panel.analytics ? Number(panel.analytics.projected_used_at_reset || 0) : 0

                onPointsChanged: requestPaint()
                onLineColorChanged: requestPaint()
                onProjectedValChanged: requestPaint()
                onWidthChanged: requestPaint()

                onPaint: {
                    const ctx = getContext("2d")
                    ctx.reset()
                    const w = width
                    const h = height
                    if (w <= 4 || h <= 4)
                        return

                    const padTop = 8
                    const padBottom = 8
                    const padLeft = 4
                    const padRight = 4
                    const plotW = w - padLeft - padRight
                    const plotH = h - padTop - padBottom

                    function yFor(pct) {
                        const clamped = Math.max(0, Math.min(100, pct))
                        return padTop + plotH * (1 - clamped / 100)
                    }

                    // 100% limit line and 50% mid guide
                    ctx.save()
                    ctx.strokeStyle = Qt.rgba(fgColor.r, fgColor.g, fgColor.b, 0.16)
                    ctx.lineWidth = 1
                    ctx.setLineDash([3, 3])
                    ctx.beginPath()
                    ctx.moveTo(padLeft, yFor(100))
                    ctx.lineTo(padLeft + plotW, yFor(100))
                    ctx.moveTo(padLeft, yFor(50))
                    ctx.lineTo(padLeft + plotW, yFor(50))
                    ctx.stroke()
                    ctx.restore()

                    const pts = trendCanvas.points
                    if (!pts || pts.length === 0)
                        return

                    // Reserve right 28% of plot for projected trajectory
                    const historyW = plotW * 0.72
                    const projStartX = padLeft + historyW
                    const projEndX = padLeft + plotW

                    const coords = []
                    if (pts.length === 1) {
                        coords.push({ x: padLeft, y: yFor(pts[0].u) })
                        coords.push({ x: projStartX, y: yFor(pts[0].u) })
                    } else {
                        const tMin = pts[0].t
                        const tMax = Math.max(pts[pts.length - 1].t, tMin + 1)
                        for (let i = 0; i < pts.length; i++) {
                            const frac = (pts[i].t - tMin) / (tMax - tMin)
                            coords.push({
                                x: padLeft + frac * historyW,
                                y: yFor(pts[i].u)
                            })
                        }
                    }

                    // Area fill under history line
                    ctx.save()
                    const grad = ctx.createLinearGradient(0, padTop, 0, padTop + plotH)
                    grad.addColorStop(0, Qt.rgba(lineColor.r, lineColor.g, lineColor.b, 0.28))
                    grad.addColorStop(1, Qt.rgba(lineColor.r, lineColor.g, lineColor.b, 0.02))
                    ctx.fillStyle = grad
                    ctx.beginPath()
                    ctx.moveTo(coords[0].x, padTop + plotH)
                    for (let i = 0; i < coords.length; i++)
                        ctx.lineTo(coords[i].x, coords[i].y)
                    ctx.lineTo(coords[coords.length - 1].x, padTop + plotH)
                    ctx.closePath()
                    ctx.fill()
                    ctx.restore()

                    // History line
                    ctx.save()
                    ctx.strokeStyle = lineColor
                    ctx.lineWidth = 2
                    ctx.lineJoin = "round"
                    ctx.lineCap = "round"
                    ctx.beginPath()
                    ctx.moveTo(coords[0].x, coords[0].y)
                    for (let i = 1; i < coords.length; i++)
                        ctx.lineTo(coords[i].x, coords[i].y)
                    ctx.stroke()
                    ctx.restore()

                    // Dashed projection line from last history point toward reset/limit
                    const lastPt = coords[coords.length - 1]
                    const lastUsed = pts[pts.length - 1].u
                    const targetPct = Math.max(lastUsed, Math.min(100, trendCanvas.projectedVal))
                    let targetX = projEndX
                    if (trendCanvas.projectedVal > 100 && trendCanvas.projectedVal > lastUsed) {
                        const fracTo100 = (100 - lastUsed) / (trendCanvas.projectedVal - lastUsed)
                        targetX = projStartX + Math.max(0.15, Math.min(1, fracTo100)) * (projEndX - projStartX)
                    }
                    const targetY = yFor(targetPct)

                    ctx.save()
                    ctx.strokeStyle = Qt.rgba(lineColor.r, lineColor.g, lineColor.b, 0.75)
                    ctx.lineWidth = 1.8
                    ctx.setLineDash([4, 3])
                    ctx.beginPath()
                    ctx.moveTo(lastPt.x, lastPt.y)
                    ctx.lineTo(targetX, targetY)
                    ctx.stroke()
                    ctx.restore()

                    // Current reading dot
                    ctx.save()
                    ctx.fillStyle = lineColor
                    ctx.beginPath()
                    ctx.arc(lastPt.x, lastPt.y, 3.2, 0, Math.PI * 2)
                    ctx.fill()
                    ctx.restore()
                }
            }
        }
    }
}
