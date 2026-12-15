/**
 * A source link's hover bubble: the address until the gateway answers, then
 * `<label>: <title>`. A found title is read once per canonical url, on the first
 * open and never on render, and becomes the link's accessible description. An
 * empty or failed answer keeps the address and is read again on the next open.
 * A failed read also opens a notice with no control in a popover anchored to
 * the hovered link, outside the rendered Markdown, which Escape, a press outside
 * it or a scroll that moves the link closes, and the next open reads again; a
 * non-owner's refusal is an empty answer and raises none, and a relayed pane
 * reads nothing.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, within } from '@testing-library/react'
import MarkdownRenderer from '../components/MarkdownRenderer'
import Clickable from '../components/Clickable'
import { ApiError } from '../api/apiError'
import { api } from '../api/client'
import { queryClient } from '../api/queryClient'
import { LINK_ADDRESS_DELAY_MS } from '../components/markdown/linkAddressTip'
import { registerSourceProvider, resetSourceProvidersForTests, type SourceProviderDescriptor } from '../utils/pullRequestLinks'

const pane = vi.hoisted(() => ({ relayed: false }))
vi.mock('../lib/basePath', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../lib/basePath')>()),
  isRelayedPane: () => pane.relayed,
}))

const PR_URL = 'https://github.com/o/r/pull/12'

beforeEach(() => {
  vi.useFakeTimers()
  queryClient.clear()
})
afterEach(() => {
  pane.relayed = false
  vi.restoreAllMocks()
  resetSourceProvidersForTests()
  queryClient.clear()
  vi.useRealTimers()
})

/** Rest the pointer on `el` until its bubble opens, then let the read settle. */
async function hover(el: Element) {
  fireEvent.mouseEnter(el)
  await act(async () => { await vi.advanceTimersByTimeAsync(LINK_ADDRESS_DELAY_MS) })
}

async function settle() {
  await act(async () => { await vi.advanceTimersByTimeAsync(10) })
}

function stubTitle(answer: () => Promise<{ title: string }>) {
  return vi.spyOn(api, 'sourceTitle').mockImplementation(answer)
}

const FAILED = "Couldn't load this link's title."
const notice = () => screen.queryByTestId('source-title-error')

describe('source chip title bubble', () => {
  it('reads nothing until the bubble first opens', async () => {
    const read = stubTitle(() => Promise.resolve({ title: 'Fix the flaky test' }))
    render(<MarkdownRenderer content={`See ${PR_URL} and ${PR_URL}.`} />)
    expect(read).not.toHaveBeenCalled()

    const [chip] = screen.getAllByRole('link', { name: /o\/r#12/ })
    fireEvent.mouseEnter(chip)
    fireEvent.mouseLeave(chip)
    await act(async () => { await vi.advanceTimersByTimeAsync(LINK_ADDRESS_DELAY_MS) })
    expect(read).not.toHaveBeenCalled()
  })

  it('makes a found title the link\'s accessible description', async () => {
    stubTitle(() => Promise.resolve({ title: 'Fix the flaky test' }))
    render(<MarkdownRenderer content={`See ${PR_URL} now.`} />)
    const chip = screen.getByRole('link', { name: /o\/r#12/ })
    expect(chip).not.toHaveAttribute('aria-describedby')

    await hover(chip)
    await settle()
    fireEvent.mouseLeave(chip)
    expect(screen.queryByRole('tooltip')).toBeNull()
    expect(chip).toHaveAccessibleDescription('o/r#12: Fix the flaky test')
  })

  it('keeps a found title outside the rendered Markdown text', async () => {
    stubTitle(() => Promise.resolve({ title: 'Fix the flaky test' }))
    const { container } = render(<MarkdownRenderer content={`See ${PR_URL} now.`} />)
    const chip = screen.getByRole('link', { name: /o\/r#12/ })

    await hover(chip)
    await settle()
    expect(container).not.toHaveTextContent('Fix the flaky test')
  })

  it('opens on keyboard focus, reads the title, and closes on Escape', async () => {
    const read = stubTitle(() => Promise.resolve({ title: 'Fix the flaky test' }))
    render(<MarkdownRenderer content={`See ${PR_URL} now.`} />)
    const chip = screen.getByRole('link', { name: /o\/r#12/ })

    act(() => { chip.focus() })
    await settle()
    expect(read).toHaveBeenCalledWith(PR_URL)
    expect(screen.getByRole('tooltip')).toHaveTextContent('o/r#12: Fix the flaky test')

    fireEvent.keyDown(window, { key: 'Escape' })
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('titles a link whose text the author wrote', async () => {
    stubTitle(() => Promise.resolve({ title: 'Fix the flaky test' }))
    render(<MarkdownRenderer content={`See [the fix](${PR_URL}) now.`} />)
    await hover(screen.getByRole('link', { name: /the fix/ }))
    await settle()
    expect(screen.getByRole('tooltip')).toHaveTextContent('o/r#12: Fix the flaky test')
  })

  it('shows the address while loading, then the chip label and the title', async () => {
    let resolve: (value: { title: string }) => void = () => {}
    const read = stubTitle(() => new Promise(r => { resolve = r }))
    render(<MarkdownRenderer content={`See ${PR_URL} now.`} />)
    const chip = screen.getByRole('link', { name: /o\/r#12/ })
    expect(chip).not.toHaveAttribute('title')

    await hover(chip)
    expect(screen.getByRole('tooltip')).toHaveTextContent(PR_URL)
    expect(read).toHaveBeenCalledWith(PR_URL)

    resolve({ title: 'Fix the flaky test' })
    await settle()
    expect(screen.getByRole('tooltip')).toHaveTextContent('o/r#12: Fix the flaky test')
  })

  it('reads one url once, across hovers and chips', async () => {
    const read = stubTitle(() => Promise.resolve({ title: 'Fix the flaky test' }))
    render(<MarkdownRenderer content={`See ${PR_URL} and again ${PR_URL}.`} />)
    const [first, second] = screen.getAllByRole('link', { name: /o\/r#12/ })

    await hover(first)
    fireEvent.mouseLeave(first)
    await hover(first)
    fireEvent.mouseLeave(first)
    await hover(second)
    expect(screen.getByRole('tooltip')).toHaveTextContent('o/r#12: Fix the flaky test')
    expect(read).toHaveBeenCalledTimes(1)
  })

  it.each([
    ['an empty title', () => Promise.resolve({ title: '' }), false],
    ['a failed read', () => Promise.reject(new Error('503')), true],
  ])('keeps the address on %s and reads again on the next open', async (_case, answer, failed) => {
    const read = stubTitle(answer)
    render(<MarkdownRenderer content={`See ${PR_URL} now.`} />)
    const chip = screen.getByRole('link', { name: /o\/r#12/ })
    await hover(chip)
    await settle()
    expect(screen.getByRole('tooltip')).toHaveTextContent(PR_URL)
    expect(chip).not.toHaveAttribute('aria-describedby')
    expect(notice() !== null).toBe(failed)

    read.mockImplementation(() => Promise.resolve({ title: 'Fix the flaky test' }))
    fireEvent.mouseLeave(chip)
    await hover(chip)
    await settle()
    expect(read).toHaveBeenCalledTimes(2)
    expect(screen.getByRole('tooltip')).toHaveTextContent('o/r#12: Fix the flaky test')
    expect(notice()).toBeNull()
  })

  it.each([
    ['a proxy 504', () => new ApiError(504, 'Gateway Timeout')],
    ['a 403 with another code', () => new ApiError(403, 'Denied', JSON.stringify({ error: 'Denied', code: 'mode_disabled_by_policy' }))],
  ])('puts %s in a popover that takes no focus, and a re-hover reads again', async (_case, error) => {
    const read = stubTitle(() => Promise.reject(error()))
    render(<MarkdownRenderer content={`See ${PR_URL} now.`} />)
    const chip = screen.getByRole('link', { name: /o\/r#12/ })
    await hover(chip)
    await settle()
    expect(screen.getByRole('tooltip')).toHaveTextContent(PR_URL)

    // Still there once the bubble closes, in its popover, with focus left where it was
    // and nothing in it to take focus.
    fireEvent.mouseLeave(chip)
    expect(screen.queryByRole('tooltip')).toBeNull()
    expect(notice()).toHaveTextContent(FAILED)
    const popover = screen.getByRole('dialog', { name: FAILED })
    expect(popover).toContainElement(notice())
    expect(popover).not.toContainElement(document.activeElement as HTMLElement)
    expect(within(popover).queryAllByRole('button')).toHaveLength(0)

    let resolve: (value: { title: string }) => void = () => {}
    read.mockImplementation(() => new Promise(r => { resolve = r }))
    await hover(chip)
    await settle()
    expect(read).toHaveBeenCalledTimes(2)
    // The notice holds while that read runs.
    expect(notice()).toHaveTextContent(FAILED)

    resolve({ title: 'Fix the flaky test' })
    await settle()
    expect(notice()).toBeNull()
    expect(screen.getByRole('tooltip')).toHaveTextContent('o/r#12: Fix the flaky test')
    expect(chip).toHaveAccessibleDescription('o/r#12: Fix the flaky test')
  })

  it('leaves keyboard focus on the chip while the notice opens and goes', async () => {
    const read = stubTitle(() => Promise.reject(new ApiError(504, 'Gateway Timeout')))
    render(<MarkdownRenderer content={`See ${PR_URL} now.`} />)
    const chip = screen.getByRole('link', { name: /o\/r#12/ })

    act(() => { chip.focus() })
    await settle()
    expect(notice()).toHaveTextContent(FAILED)
    // Nothing in the notice can hold focus, so no way of closing it strands focus there.
    expect(within(screen.getByRole('dialog', { name: FAILED })).queryAllByRole('button')).toHaveLength(0)
    expect(document.activeElement).toBe(chip)

    read.mockImplementation(() => Promise.resolve({ title: 'Fix the flaky test' }))
    act(() => { chip.blur() })
    act(() => { chip.focus() })
    await settle()
    expect(read).toHaveBeenCalledTimes(2)
    expect(notice()).toBeNull()
    expect(document.activeElement).toBe(chip)
    expect(screen.getByRole('tooltip')).toHaveTextContent('o/r#12: Fix the flaky test')
  })

  it("keeps a non-owner's refusal silent: the address, no notice", async () => {
    // As `jSourceTitle` throws it: the refusal stays out of the journal, but it still rejects.
    const refusal = () => new ApiError(403, 'Only the dashboard owner can do that.', JSON.stringify({ error: 'Only the dashboard owner can do that.', code: 'owner_only' }))
    const read = stubTitle(() => Promise.reject(refusal()))
    render(<MarkdownRenderer content={`See ${PR_URL} now.`} />)
    const chip = screen.getByRole('link', { name: /o\/r#12/ })
    await hover(chip)
    await settle()
    expect(screen.getByRole('tooltip')).toHaveTextContent(PR_URL)
    expect(chip).not.toHaveAttribute('aria-describedby')
    expect(notice()).toBeNull()

    fireEvent.mouseLeave(chip)
    await hover(chip)
    await settle()
    expect(read).toHaveBeenCalledTimes(2)
    expect(notice()).toBeNull()
    expect(screen.queryByRole('dialog', { name: FAILED })).toBeNull()
  })

  it('reads nothing in a relayed pane, whose relay refuses the route: the address, no notice', async () => {
    pane.relayed = true
    const read = stubTitle(() => Promise.reject(new ApiError(404, 'Not Found')))
    render(<MarkdownRenderer content={`See ${PR_URL} now.`} />)
    const chip = screen.getByRole('link', { name: /o\/r#12/ })
    await hover(chip)
    await settle()
    expect(read).not.toHaveBeenCalled()
    expect(screen.getByRole('tooltip')).toHaveTextContent(PR_URL)
    expect(notice()).toBeNull()
  })

  it.each([
    ['a paragraph', `See ${PR_URL} before you merge.\n\nThen ship it.`],
    ['a tight list item', `- See ${PR_URL} before you merge.\n- Then ship it.`],
  ])('keeps the notice outside the rendered Markdown in %s, so a selection never quotes it', async (_case, content) => {
    stubTitle(() => Promise.reject(new ApiError(504, 'Gateway Timeout')))
    const { container } = render(<MarkdownRenderer content={content} />)
    const chip = screen.getByRole('link', { name: /o\/r#12/ })
    await hover(chip)
    await settle()
    fireEvent.mouseLeave(chip)
    expect(screen.getByTestId('source-title-error')).toHaveTextContent(FAILED)

    expect(container).not.toContainElement(notice())
    expect(container.querySelector('[data-paragraph-notices]')).toBeNull()
    // What a comment saves as its quote: a range's text over the document root,
    // here from the chip's block into the next one.
    const selection = document.createRange()
    selection.selectNodeContents(container)
    expect(selection.toString()).toContain('See o/r#12 before you merge.')
    expect(selection.toString()).toContain('Then ship it.')
    expect(selection.toString()).not.toContain(FAILED)
  })

  it.each([
    ['Escape', () => { fireEvent.keyDown(document, { key: 'Escape' }) }],
    // A press is a pointerdown and then a click: the popover waits for the
    // click before it treats a primary-button press outside as one.
    ['a press outside it', () => { fireEvent.pointerDown(document.body); fireEvent.click(document.body) }],
  ])('closes the notice on %s until the next read, whose failure shows it again', async (_case, close) => {
    const read = stubTitle(() => Promise.reject(new ApiError(504, 'Gateway Timeout')))
    render(<MarkdownRenderer content={`See ${PR_URL} now.`} />)
    const chip = screen.getByRole('link', { name: /o\/r#12/ })
    await hover(chip)
    await settle()
    fireEvent.mouseLeave(chip)
    expect(notice()).toHaveTextContent(FAILED)

    // Radix starts listening for a press outside a timer tick after the popover mounts.
    await settle()
    close()
    await settle()
    expect(notice()).toBeNull()
    expect(read).toHaveBeenCalledTimes(1)

    await hover(chip)
    await settle()
    expect(read).toHaveBeenCalledTimes(2)
    expect(notice()).toHaveTextContent(FAILED)
  })

  it('closes the notice on a scroll that moves its link, not on a scroll elsewhere', async () => {
    const read = stubTitle(() => Promise.reject(new ApiError(504, 'Gateway Timeout')))
    render(
      <>
        <div data-testid="transcript"><MarkdownRenderer content={`See ${PR_URL} now.`} /></div>
        <div data-testid="side-panel" />
      </>,
    )
    const chip = screen.getByRole('link', { name: /o\/r#12/ })
    await hover(chip)
    await settle()
    fireEvent.mouseLeave(chip)
    expect(notice()).toHaveTextContent(FAILED)

    // A scroller that does not hold the link leaves the popover where it points.
    fireEvent.scroll(screen.getByTestId('side-panel'))
    await settle()
    expect(notice()).toHaveTextContent(FAILED)

    // The link's own pane scrolling would carry the link out from under it.
    fireEvent.scroll(screen.getByTestId('transcript'))
    await settle()
    expect(notice()).toBeNull()

    await hover(chip)
    await settle()
    expect(read).toHaveBeenCalledTimes(2)
    expect(notice()).toHaveTextContent(FAILED)
  })

  it("keeps a read's failure closed after a scroll moves its link while it runs", async () => {
    let reject: (error: unknown) => void = () => {}
    const read = stubTitle(() => new Promise((_resolve, r) => { reject = r }))
    render(<div data-testid="transcript"><MarkdownRenderer content={`See ${PR_URL} now.`} /></div>)
    const chip = screen.getByRole('link', { name: /o\/r#12/ })
    await hover(chip)
    await settle()
    expect(read).toHaveBeenCalledTimes(1)

    // The reader scrolled the link away before the read failed.
    fireEvent.scroll(screen.getByTestId('transcript'))
    reject(new ApiError(504, 'Gateway Timeout'))
    await settle()
    expect(notice()).toBeNull()
  })

  it("opens a read's failure after a scroll elsewhere while it runs", async () => {
    let reject: (error: unknown) => void = () => {}
    stubTitle(() => new Promise((_resolve, r) => { reject = r }))
    render(
      <>
        <div data-testid="transcript"><MarkdownRenderer content={`See ${PR_URL} now.`} /></div>
        <div data-testid="side-panel" />
      </>,
    )
    const chip = screen.getByRole('link', { name: /o\/r#12/ })
    await hover(chip)
    await settle()
    expect(notice()).toBeNull()

    // This scroll does not move the link.
    fireEvent.mouseLeave(chip)
    fireEvent.scroll(screen.getByTestId('side-panel'))
    reject(new ApiError(504, 'Gateway Timeout'))
    await settle()
    expect(notice()).toHaveTextContent(FAILED)
  })

  it('shows the failure of a read still running when the reader comes back to its scrolled link', async () => {
    let reject: (error: unknown) => void = () => {}
    const read = stubTitle(() => new Promise((_resolve, r) => { reject = r }))
    render(<div data-testid="transcript"><MarkdownRenderer content={`See ${PR_URL} now.`} /></div>)
    const chip = screen.getByRole('link', { name: /o\/r#12/ })
    await hover(chip)
    await settle()
    fireEvent.scroll(screen.getByTestId('transcript'))
    fireEvent.mouseLeave(chip)

    await hover(chip)
    await settle()
    expect(read).toHaveBeenCalledTimes(1)
    fireEvent.mouseLeave(chip)
    reject(new ApiError(504, 'Gateway Timeout'))
    await settle()
    expect(notice()).toHaveTextContent(FAILED)
  })

  it('keeps a click on the notice from reaching a clickable host row, idle or while a read runs', async () => {
    const read = stubTitle(() => Promise.reject(new ApiError(504, 'Gateway Timeout')))
    const openRow = vi.fn()
    render(<Clickable onClick={openRow}><MarkdownRenderer content={`See ${PR_URL} now.`} /></Clickable>)
    const chip = screen.getByRole('link', { name: /o\/r#12/ })
    await hover(chip)
    await settle()
    fireEvent.click(within(notice()!).getByText(FAILED))
    expect(openRow).not.toHaveBeenCalled()

    let resolve: (value: { title: string }) => void = () => {}
    read.mockImplementation(() => new Promise(r => { resolve = r }))
    fireEvent.mouseLeave(chip)
    await hover(chip)
    await settle()
    expect(read).toHaveBeenCalledTimes(2)
    fireEvent.click(within(notice()!).getByText(FAILED))
    expect(openRow).not.toHaveBeenCalled()

    resolve({ title: 'Fix the flaky test' })
    await settle()
    expect(notice()).toBeNull()
  })

  it('raises the notice for the hovered link only, not every link to that change', async () => {
    stubTitle(() => Promise.reject(new ApiError(504, 'Gateway Timeout')))
    render(<MarkdownRenderer content={`See ${PR_URL}.\n\nAnd again ${PR_URL}.`} />)
    const links = screen.getAllByRole('link', { name: /o\/r#12/ })
    expect(links).toHaveLength(2)
    await hover(links[0])
    await settle()
    const notices = screen.getAllByTestId('source-title-error')
    expect(notices).toHaveLength(1)
    expect(screen.getByRole('dialog', { name: FAILED })).toContainElement(notices[0])
  })

  it("raises a later read's failure on the link that asked, not on one an earlier read answered", async () => {
    const read = stubTitle(() => Promise.resolve({ title: '' }))
    render(<MarkdownRenderer content={`See ${PR_URL} and ${PR_URL}.`} />)
    const [first, second] = screen.getAllByRole('link', { name: /o\/r#12/ })
    await hover(first)
    await settle()
    fireEvent.mouseLeave(first)
    expect(notice()).toBeNull()

    read.mockImplementation(() => Promise.reject(new ApiError(504, 'Gateway Timeout')))
    await hover(second)
    await settle()
    expect(read).toHaveBeenCalledTimes(2)
    expect(screen.queryAllByTestId('source-title-error')).toHaveLength(1)
  })

  it('raises no notice on a link first opened while a failure stands until its own read fails', async () => {
    const read = stubTitle(() => Promise.reject(new ApiError(504, 'Gateway Timeout')))
    render(<MarkdownRenderer content={`See ${PR_URL} and ${PR_URL}.`} />)
    const [first, second] = screen.getAllByRole('link', { name: /o\/r#12/ })
    await hover(first)
    await settle()
    fireEvent.mouseLeave(first)
    expect(screen.queryAllByTestId('source-title-error')).toHaveLength(1)

    let reject: (error: unknown) => void = () => {}
    read.mockImplementation(() => new Promise((_resolve, r) => { reject = r }))
    await hover(second)
    await settle()
    expect(read).toHaveBeenCalledTimes(2)
    // That read is still running: the failure standing is the first link's alone.
    expect(screen.queryAllByTestId('source-title-error')).toHaveLength(1)

    act(() => { reject(new ApiError(504, 'Gateway Timeout')) })
    await settle()
    expect(screen.queryAllByTestId('source-title-error')).toHaveLength(2)
  })

  it('names a Jira chip by its key and reads its canonical url', async () => {
    const read = stubTitle(() => Promise.resolve({ title: 'Crash on start' }))
    render(<MarkdownRenderer content="Tracked in https://acme.atlassian.net/browse/PROJ-9 today." />)
    await hover(screen.getByRole('link', { name: /PROJ-9/ }))
    await settle()
    expect(read).toHaveBeenCalledWith('https://acme.atlassian.net/browse/PROJ-9')
    expect(screen.getByRole('tooltip')).toHaveTextContent('PROJ-9: Crash on start')
  })

  it("titles a registered provider's change chip", async () => {
    const descriptor: SourceProviderDescriptor = {
      id: 'acme',
      displayName: 'Acme Review',
      parse(url) {
        const match = url.hostname === 'review.acme.example' ? /^\/cr\/(\d+)$/.exec(url.pathname) : null
        return match
          ? { url: url.href, provider: 'acme', number: Number(match[1]), repo: 'acme', kind: 'change' }
          : null
      },
      chipLabel: link => `T-${link.number}`,
      refLabel: n => `T-${n}`,
      capabilities: { checks: false, mergeState: false, resolveThreads: false, comment: false },
    }
    registerSourceProvider(descriptor)
    stubTitle(() => Promise.resolve({ title: 'Rotate the keys' }))
    render(<MarkdownRenderer content="See https://review.acme.example/cr/45 first." />)
    await hover(screen.getByRole('link', { name: /T-45/ }))
    await settle()
    expect(screen.getByRole('tooltip')).toHaveTextContent('T-45: Rotate the keys')
  })
})
