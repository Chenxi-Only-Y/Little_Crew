export type DirectorNodeReference = { kind: "node"; name: string; nodeId: string; mention: string };
export type DirectorInputPart = string | DirectorNodeReference;

export function readDirectorInput(root: ParentNode): DirectorInputPart[] {
  const parts: DirectorInputPart[] = [];
  const append = (text: string) => {
    if (!text) return;
    const last = parts.at(-1);
    if (typeof last === "string") parts[parts.length - 1] = last + text;
    else parts.push(text);
  };
  const walk = (parent: ParentNode) => {
    for (const node of parent.childNodes) {
      if (node instanceof Text) append(node.data);
      if (!(node instanceof HTMLElement)) continue;
      const { nodeId, mention, name } = node.dataset;
      if (nodeId && mention && name) {
        parts.push({ kind: "node", nodeId, mention, name });
      } else if (node.tagName === "BR") {
        if (node !== root.lastChild) append("\n");
      } else {
        const block = node.tagName === "DIV" || node.tagName === "P";
        const last = parts.at(-1);
        if (block && node.previousSibling && !(typeof last === "string" && last.endsWith("\n"))) append("\n");
        if (!(block && node.childNodes.length === 1 && node.firstChild instanceof HTMLBRElement)) walk(node);
      }
    }
  };
  walk(root);
  return parts;
}

export function directorInputReferences(parts: DirectorInputPart[]): DirectorNodeReference[] {
  return [...new Map(parts.flatMap(part => typeof part === "string" ? [] : [[part.nodeId, part] as const])).values()];
}

export function directorInputMessage(parts: DirectorInputPart[]) {
  let message = "";
  for (const [index, part] of parts.entries()) {
    if (typeof part === "string") {
      message += part;
      continue;
    }
    if (message && !/\s$/.test(message)) message += " ";
    message += "@" + part.mention;
    const next = parts[index + 1];
    if (typeof next === "string" && !/^\s/.test(next)) message += " ";
  }
  return message.trim();
}

export function directorReferenceElement(reference: DirectorNodeReference) {
  const chip = document.createElement("span");
  chip.className = "director-attachment director-inline-reference";
  chip.contentEditable = "false";
  Object.assign(chip.dataset, { nodeId: reference.nodeId, mention: reference.mention, name: reference.name });

  const locate = document.createElement("button");
  locate.type = "button";
  locate.className = "director-reference-link";
  locate.title = "在画布定位 " + reference.name;
  locate.textContent = "@" + reference.mention;

  const remove = document.createElement("button");
  remove.type = "button";
  remove.className = "director-reference-remove";
  remove.title = "移除";
  remove.setAttribute("aria-label", "移除 " + reference.name);
  remove.textContent = "×";
  chip.append(locate, remove);
  return chip;
}
