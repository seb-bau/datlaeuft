const equipmentType = document.getElementById("type");

function updateInspectionSettings() {
  const option = equipmentType.selectedOptions[0];
  for (const group of document.querySelectorAll("[data-inspection-kind]")) {
    const blocked = option?.hasAttribute("data-exempt-" + group.dataset.inspectionKind) ?? false;
    const checkbox = group.querySelector('input[type="checkbox"]');
    if (blocked && !checkbox.disabled) {
      checkbox.dataset.saved = String(checkbox.checked);
      checkbox.checked = false;
    } else if (!blocked && checkbox.disabled) {
      checkbox.checked = checkbox.dataset.saved === "true";
    }
    checkbox.disabled = blocked;
    group.querySelector('input[type="hidden"]').disabled = blocked;
    group.querySelector("span").hidden = !blocked;
  }
}

equipmentType.addEventListener("change", updateInspectionSettings);
updateInspectionSettings();
