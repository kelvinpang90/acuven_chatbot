// Browser acceptance of the workbench, run by OpenClaw's Worker after a deploy
// (docs/product/DESIGN_BROWSER_ACCEPTANCE.md).
//
// The Worker runs this outside its sandbox, with the acceptance account's password,
// so it is reviewed as production code: only Node's own modules, no network but the
// browser's debugging address, no files, nothing printed but the contract's lines.
// Every step only reads. Signing in is the one thing that leaves a trace.
import process from 'node:process'
import { Page } from './lib/page.mjs'
import { StepFailure, fail, finish, parseInput, readInput, reportStep } from './lib/protocol.mjs'
import { checkUnassigned, openNotices } from './steps/assignment.mjs'
import {
  checkFilters,
  checkFollows,
  checkReplyClosed,
  checkTemplates,
  openConversation,
  openConversations,
} from './steps/conversations.mjs'
import { login } from './steps/login.mjs'
import { checkNoSettings } from './steps/settings.mjs'

const STEPS = new Map([
  ['login', login],
  ['open_conversations', openConversations],
  ['check_filters', checkFilters],
  ['open_conversation', openConversation],
  ['check_follows', checkFollows],
  ['check_reply_closed', checkReplyClosed],
  ['check_templates', checkTemplates],
  ['check_unassigned', checkUnassigned],
  ['open_notices', openNotices],
  ['check_no_settings', checkNoSettings],
])

// Under the command's 300 seconds, so a script that hangs still gives a verdict.
const TIME_LIMIT_MS = 285_000

let step = 'login'
const giveUp = (error) => finish({ step, code: error instanceof StepFailure ? error.code : 'page_error' })

process.on('uncaughtException', giveUp)
process.on('unhandledRejection', giveUp)
setTimeout(giveUp, TIME_LIMIT_MS).unref()

const { firstStep, input } = parseInput(await readInput())
step = firstStep
if (input === null) {
  finish({ step, code: 'login_failed' })
} else {
  try {
    const page = await Page.adopt(input.cdp, input.host)
    for (const name of input.steps) {
      step = name
      const run = STEPS.get(name)
      if (run === undefined) throw fail('assertion_failed')
      await run(page, input)
      reportStep(name)
    }
    finish(null)
  } catch (error) {
    giveUp(error)
  }
}
