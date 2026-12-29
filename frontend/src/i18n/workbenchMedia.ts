// The words of seeing an original in a conversation (CHAT-TASK-150), key for
// key and letter for letter the table in docs/design/workbench/COPY-MEDIA.md; a
// page test holds the two together. All of them at once, those CHAT-TASK-151
// uses to play a voice message or a video too. Close and the date are
// COPY-INBOX.md's, Try again COPY.md's, and are not here.

import type { WorkbenchLang } from './workbench'

const en = {
  photo: 'Photo',
  video: 'Video',
  voice: 'Voice message',
  file: 'File',
  sticker: 'Sticker',
  open_photo: 'Open photo',
  play: 'Play',
  pause: 'Pause',
  seek: 'Playback position',
  words: 'Transcript',
  no_words: 'No transcript for this one.',
  download: 'Download',
  from_customer: 'This file is from a customer. Only open it if you were expecting it.',
  getting: 'Still coming in from WhatsApp. It’ll show up here by itself.',
  missed: 'We couldn’t get this from WhatsApp. Ask the customer to send it again.',
  missed_ours: 'We couldn’t get this from WhatsApp.',
  too_big: 'Too big to save. The limit is 100 MB.',
  gone_file: 'No longer available. We only keep originals for a limited time.',
  not_loaded: 'This didn’t load.',
  cant_play: 'Your browser can’t play this. Download it instead.',
}

export type WorkbenchMediaKey = keyof typeof en
export type WorkbenchMediaText = Record<WorkbenchMediaKey, string>

const zh: WorkbenchMediaText = {
  photo: '照片',
  video: '视频',
  voice: '语音',
  file: '文件',
  sticker: '贴图',
  open_photo: '放大照片',
  play: '播放',
  pause: '暂停',
  seek: '播放位置',
  words: '转成的文字',
  no_words: '这条没有转成文字。',
  download: '下载',
  from_customer: '文件来自顾客，打开前请留意。',
  getting: '正在从 WhatsApp 取，好了会自动显示。',
  missed: '没能从 WhatsApp 取到，请顾客再发一次。',
  missed_ours: '没能从 WhatsApp 取到。',
  too_big: '太大了，没有保存。上限是 100 MB。',
  gone_file: '原件已过期，不再保留。',
  not_loaded: '没有加载出来。',
  cant_play: '这个浏览器放不了，请下载后再打开。',
}

export const WORKBENCH_MEDIA_TEXT: Record<WorkbenchLang, WorkbenchMediaText> = { en, zh }
