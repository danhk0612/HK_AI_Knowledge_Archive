// Fragments from earlier versions arrive only in the browser.
const fragment = location.hash.slice(1);
const sections = {
    "settings-telegram": "telegram", "bot-sources": "telegram", "collection-limits": "telegram",
    "settings-members": "members", "settings-data": "data", "desktop-job": "data", "data-cleanup": "data",
    "settings-ai": "ai", "question-budget": "ai", "settings-brand": "brand", "settings-reset": "reset"
};
if (Object.hasOwn(sections, fragment)) {
    const link = document.querySelector('.admin-index a[href$="/' + sections[fragment] + '"]');
    if (link) location.replace(link.href + (fragment.startsWith("settings-") ? "" : location.hash));
}
