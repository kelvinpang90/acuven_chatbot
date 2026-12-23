import { useEffect, useRef, useState } from 'react'
import type { WorkbenchLang, WorkbenchText } from '../i18n/workbench'
import { WORKBENCH_SETTINGS_TEXT } from '../i18n/workbenchSettings'
import { ANSWER_WAIT_MS, readGroups, type WorkbenchGroup } from '../workbenchApi'
import { SettingsBad, SettingsBones } from './WorkbenchSettings'

// The settings' groups (CHAT-TASK-120), after the boards groups-desktop,
// groups-desktop-zh and groups-phone, without their buttons: creating,
// renaming and deleting a group are CHAT-TASK-122's, choosing its members 123's.
//
// Read each time the part is drawn: the bones meanwhile; not read, or no answer
// within 15 seconds, set_bad, bad_sub and Try again; a 401 or 403
// password_change_required is the page's (`onLost`). An answer that comes once
// the part has gone is dropped.
//
// In the order the answer gives, a card for each group: its name, `g_default`
// after the default group's, and the usernames of its members whose accounts
// are on, in the answer's order, after a comma or 、; with none, g_none, yellow.
// No group at all, g_empty_h; g_empty_sub, which says to create one, comes with
// creating (CHAT-TASK-122). Names are shown as they are, never as markup.

type Read = { kind: 'loading' } | { kind: 'failed' } | { kind: 'ready'; groups: WorkbenchGroup[] }

export default function WorkbenchGroups({
  lang,
  t,
  onLost,
}: {
  lang: WorkbenchLang
  t: WorkbenchText
  onLost: (failure: unknown) => boolean
}) {
  const words = WORKBENCH_SETTINGS_TEXT[lang]
  const lostRef = useRef(onLost)
  const [attempt, setAttempt] = useState(0)
  const [read, setRead] = useState<Read>({ kind: 'loading' })

  useEffect(() => {
    lostRef.current = onLost
  })

  useEffect(() => {
    const controller = new AbortController()
    readGroups({ signal: controller.signal, wait: ANSWER_WAIT_MS }).then(
      (groups) => {
        if (!controller.signal.aborted) setRead({ kind: 'ready', groups })
      },
      (failure: unknown) => {
        if (!controller.signal.aborted && !lostRef.current(failure)) setRead({ kind: 'failed' })
      },
    )
    return () => controller.abort()
  }, [attempt])

  function readAgain() {
    setRead({ kind: 'loading' })
    setAttempt((count) => count + 1)
  }

  if (read.kind === 'loading') return <SettingsBones />
  if (read.kind === 'failed') return <SettingsBad lang={lang} t={t} onRetry={readAgain} />
  return (
    <>
      <div className="wb-set-intro">
        <div>
          <h2>{words.p_groups}</h2>
          <p>{words.g_sub}</p>
        </div>
      </div>
      {read.groups.length === 0 ? (
        <div className="wb-blank wb-set-empty">
          <h2>{words.g_empty_h}</h2>
        </div>
      ) : (
        <ul className="wb-things">
          {read.groups.map((group) => {
            const members = group.members.filter((member) => member.enabled).map((member) => member.username)
            return (
              <li key={group.id} className="wb-thing" data-group={group.id}>
                <div className="wb-about">
                  <h3>
                    <span className="wb-thing-name">{group.name}</span>
                    {group.default && <span className="wb-role">{words.g_default}</span>}
                  </h3>
                  {members.length > 0 ? (
                    <p>{members.join(lang === 'zh' ? '、' : ', ')}</p>
                  ) : (
                    <p className="wb-thing-none">{words.g_none}</p>
                  )}
                </div>
              </li>
            )
          })}
        </ul>
      )}
    </>
  )
}
