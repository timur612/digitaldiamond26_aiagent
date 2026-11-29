export const textAttachmentAccept = ".txt,.md,.sql,.csv,.json,.py,.js,.ts,.log,.ipynb";

export function isTextAttachment(file: File) {
  return /\.(?:txt|md|sql|csv|json|py|js|ts|log|ipynb)$/i.test(file.name);
}
