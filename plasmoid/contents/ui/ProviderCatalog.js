.pragma library

var providers = [
    {
        provider_id: "antigravity", display_name: "Antigravity",
        icon: "provider-antigravity.svg", color: "#4285f4", default_metric: "weekly",
        metrics: [
            { id: "session", title: "Session", short_label: "S" },
            { id: "weekly", title: "Weekly", short_label: "W" },
            { id: "argon_weekly", title: "Argon Weekly", short_label: "ArW" },
            { id: "claude_pool", title: "Claude", short_label: "Cl" },
            { id: "claude_pool_weekly", title: "Claude Weekly", short_label: "ClW" }
        ]
    },
    {
        provider_id: "claude", display_name: "Claude Code",
        icon: "provider-claude.svg", color: "#d97757", default_metric: "weekly",
        metrics: [
            { id: "session", title: "Session", short_label: "S" },
            { id: "weekly", title: "Weekly", short_label: "W" },
            { id: "sonnet", title: "Sonnet", short_label: "So" },
            { id: "fable", title: "Fable", short_label: "F" },
            { id: "extra_usage", title: "Extra Usage", short_label: "E" },
            { id: "resets", title: "Resets", short_label: "R" }
        ]
    }
]

// Providers added after a release that stored its own tracking list. A
// schema upgrade tracks each once; turning one off later is kept.
var addedInSchema = {}

function byId(providerId) {
    for (let index = 0; index < providers.length; index++) {
        if (providers[index].provider_id === providerId)
            return providers[index]
    }
    return null
}

function metric(providerId, metricId) {
    const provider = byId(providerId)
    if (!provider)
        return null
    for (let index = 0; index < provider.metrics.length; index++) {
        if (provider.metrics[index].id === metricId)
            return provider.metrics[index]
    }
    return null
}

function providerIds() {
    const result = []
    for (let index = 0; index < providers.length; index++)
        result.push(providers[index].provider_id)
    return result
}
