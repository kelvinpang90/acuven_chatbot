// The words of coming into the workbench from the CRM (CHAT-TASK-127), key for
// key and letter for letter the table in docs/design/workbench/COPY-CRM.md; a
// page test holds the two together. All of them at once, `kept_text` too, which
// CHAT-TASK-128 uses. In braces, what is filled in.

import type { WorkbenchLang } from './workbench'

const en = {
  crm_open: 'Opening your chat…',
  sw_h: 'Switch to your CRM account?',
  sw_sub: 'You’re signed in as {name}. To open this chat, we’ll sign you out and use your CRM account instead.',
  sw_care: 'If you didn’t just click “Reply in workbench” in the CRM yourself, don’t switch.',
  sw_go: 'Switch account',
  sw_going: 'Switching…',
  sw_stay: 'Stay signed in as {name}',
  link_h: 'This link didn’t work',
  link_sub: 'Links from the CRM last one minute and work once. Go back to the CRM and click “Reply in workbench” again.',
  link_help: 'If it keeps happening, ask whoever set up your account.',
  link_in: 'Sign in with a password',
  link_inbox: 'Go to your inbox',
  pause_h: 'Sign-in is paused',
  pause_sub: 'There were too many failed attempts. This clears on its own within an hour.',
  not_opened: 'We couldn’t open the chat you came for. Someone else may be looking after that customer now.',
  as_me: 'Signed in as {name}',
  kept_text: 'Here’s what you were writing. Copy it if you still need it.',
  crm_out: 'You’ve been signed out. To get back in, click “Reply in workbench” in the CRM.',
}

export type WorkbenchCrmKey = keyof typeof en
export type WorkbenchCrmText = Record<WorkbenchCrmKey, string>

const zh: WorkbenchCrmText = {
  crm_open: '正在打开对话…',
  sw_h: '换成 CRM 带来的账号？',
  sw_sub: '你现在登录的是 {name}。要打开这段对话，会先退出它，换成你在 CRM 里的账号。',
  sw_care: '如果不是你自己刚在 CRM 里点了「去回复」，请不要换。',
  sw_go: '换账号',
  sw_going: '正在换…',
  sw_stay: '不换，继续用 {name}',
  link_h: '这个链接进不来',
  link_sub: '从 CRM 来的链接一分钟内有效，而且只能用一次。请回到 CRM，重新点「去回复」。',
  link_help: '如果一直进不来，请联系给你开通账号的人。',
  link_in: '用密码登录',
  link_inbox: '回到对话',
  pause_h: '暂时不能登录',
  pause_sub: '失败的次数太多了，最长一小时后自动恢复。',
  not_opened: '你要找的那段对话没有打开，那位顾客可能已经由别人负责。',
  as_me: '登录账号：{name}',
  kept_text: '这是你刚才写的，还要用的话请先复制。',
  crm_out: '登录已失效。请回到 CRM 点「去回复」重新进来。',
}

export const WORKBENCH_CRM_TEXT: Record<WorkbenchLang, WorkbenchCrmText> = { en, zh }

/** A username put where `{name}` is. */
export function withName(text: string, name: string): string {
  return text.split('{name}').join(name)
}
