const form = document.getElementById("privacy");
const levels = JSON.parse(form.dataset.presets);
const level = form.elements.level;
level.addEventListener("change", () => {
    const preset = levels[level.value];
    if (!preset) return;
    for (const [type, rule] of Object.entries(preset)) {
        form.elements[type + "_enabled"].checked = rule.enabled;
        form.elements[type + "_store"].value = rule.store;
        form.elements[type + "_ai"].value = rule.ai;
    }
});
form.querySelector("tbody").addEventListener("change", () => { level.value = "custom"; });
