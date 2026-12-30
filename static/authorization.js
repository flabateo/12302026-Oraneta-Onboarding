"use strict";
document.addEventListener("click", async (event) => {
    const button = event.target.closest("button[data-copy]");
    if (!button) return;
    const field = document.getElementById(button.dataset.copy);
    const feedback = document.getElementById(button.dataset.copy + "-feedback");
    if (!field || !feedback) return;
    try {
        await navigator.clipboard.writeText(field.value);
        feedback.textContent = "Enlace copiado.";
    } catch (_) {
        field.focus();
        field.select();
        field.setSelectionRange(0, field.value.length);
        feedback.textContent = "Copia el enlace seleccionado (Cmd+C o Ctrl+C).";
    }
});
