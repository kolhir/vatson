// What the notes editor (watson/web/app/notes.js) takes from Tiptap, as window.Tiptap. Rebuild: npm install && npm run build
export { Editor, Extension, mergeAttributes } from '@tiptap/core';
export { StarterKit } from '@tiptap/starter-kit';
export { TaskList, TaskItem } from '@tiptap/extension-list';
export { TableKit } from '@tiptap/extension-table';
export { Image } from '@tiptap/extension-image';
export { Placeholder } from '@tiptap/extensions';
export { Plugin, PluginKey, TextSelection } from '@tiptap/pm/state';
