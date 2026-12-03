const sections = Array.from(document.querySelectorAll(".admin-group"));
const target = document.getElementById(location.hash.slice(1));
const remembered = document.getElementById(sessionStorage.getItem("admin-section"));
const current = target?.closest(".admin-group") || remembered;
if (current) current.open = true;
if (target) target.scrollIntoView();
for (const section of sections) {
    section.addEventListener("toggle", () => {
        if (section.open) sessionStorage.setItem("admin-section", section.id);
    });
}
