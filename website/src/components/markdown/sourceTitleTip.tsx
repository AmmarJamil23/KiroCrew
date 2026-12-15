import { useEffect, useId, useRef, useState, type RefObject } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { isPermissionRefusal } from '../../api/apiError'
import { api } from '../../api/client'
import { queryClient as dashboardQueryClient } from '../../api/queryClient'
import { isRelayedPane } from '../../lib/basePath'
import { queryReadFailed } from '../../utils/queryReadFailed'
import ErrorNotice from '../ErrorNotice'
import { InstantTip, scrollMovesAnchor, useInstantTip } from '../InstantTip'
import { OverlayPortal } from '../overlayRoot'
import { Popover, PopoverAnchor, PopoverContent } from '../ui/popover'
import { LINK_ADDRESS_DELAY_MS, linkTipHandlers, type AddressTipHandlers } from './linkAddressTip'

/** The react-query key of one source title, by the parser's canonical url. */
export const sourceTitleQueryKey = (url: string) => ['source-title', url] as const

/** The anchor props a source link spreads: the bubble's handlers, plus an
 *  accessible description once a title is known. */
export type SourceTitleTipHandlers = AddressTipHandlers & { 'aria-describedby'?: string }

/**
 * The hover bubble of a source link: `<label>: <title>` once the gateway has
 * answered with a title, and `address` while it is loading or when it answered
 * none or failed.
 *
 * The title is read when the bubble opens, not on render, so a long transcript
 * full of chips costs no provider read until a reader asks. A found title is
 * kept for the page's life under the link's canonical `url` (several links of
 * one change share it), through the dashboard's one client explicitly, so a
 * renderer outside the provider still has the cache. An empty or failed answer
 * is read again on the next open; a non-owner's refusal is an empty answer.
 * A relayed pane reads nothing and keeps the address: the hub's relay refuses
 * this owner route.
 *
 * A failed read also opens a notice for each link whose bubble opened for
 * that url since a read of it last succeeded and before the read failed, with
 * no open for another url between (other links to the change share the read,
 * not the notice). It holds no control, so closing
 * it never leaves focus inside it: hovering or focusing the link again reads
 * again, and the notice stays up while a read runs and goes once one
 * succeeds. Escape, a press outside it, or a scroll that moves the link
 * closes it, and that scroll during this link's read keeps that read's
 * failure from opening it. Closed, it stays closed until this link's bubble
 * opens again. It renders in a popover anchored to the link and portalled to
 * the pane's overlay root, outside the rendered document, so a selection
 * there, which a comment saves as its quote, never holds it.
 *
 * Hover and keyboard focus open the bubble as
 * for any link (`useLinkAddressTip`), and a link an app's preview card answers
 * gets that card instead.
 *
 * Unlike the address bubble, a known title is also the anchor's accessible
 * description: the address is already in the `href`, the title is not, and the
 * bubble exists only while it is open.
 */
function useSourceTitleTip(url: string, label: string, address: string): { handlers: SourceTitleTipHandlers; bubble: React.ReactNode } {
  const { t } = useTranslation()
  const descriptionId = useId()
  const { tip, tipHandlers } = useInstantTip({ placement: 'flow', openDelayMs: LINK_ADDRESS_DELAY_MS })
  const query = useQuery({
    queryKey: sourceTitleQueryKey(url),
    queryFn: () => api.sourceTitle(url).catch((e: unknown) => {
      if (isPermissionRefusal(e)) return { title: '' }
      throw e
    }),
    enabled: false,
    staleTime: Infinity,
    gcTime: Infinity,
    retry: false,
  }, dashboardQueryClient)
  const open = tip !== null
  // The url's `dataUpdatedAt` and failure count at this link's first open
  // since a read of that url last succeeded, taken again at an open for
  // another url; null before any open. A failure is this link's only if it
  // came after that open with no success between, so one that already stood
  // when the link opened is not.
  const [asked, setAsked] = useState<{ url: string; dataAt: number; errors: number } | null>(null)
  const [dismissed, setDismissed] = useState(false)
  const anchorRef = useRef<HTMLElement | null>(null)
  const { refetch } = query
  useEffect(() => {
    if (!open || isRelayedPane()) return
    const key = sourceTitleQueryKey(url)
    const state = dashboardQueryClient.getQueryState(key)
    const dataAt = state?.dataUpdatedAt ?? 0
    setAsked((prev) => (prev?.url === url && prev.dataAt === dataAt ? prev : { url, dataAt, errors: state?.errorUpdateCount ?? 0 }))
    if (dashboardQueryClient.getQueryData<{ title?: unknown }>(key)?.title) return
    setDismissed(false)
    if (dashboardQueryClient.isFetching({ queryKey: key }) > 0) return
    void refetch()
  }, [open, url, refetch])
  const ownRead = asked !== null && asked.url === url && query.dataUpdatedAt === asked.dataAt
  const noticeOpen = ownRead && query.errorUpdateCount > asked.errors && queryReadFailed(query) && !dismissed
  const watchScroll = ownRead && (noticeOpen || query.isFetching)
  useEffect(() => {
    if (!watchScroll) return
    // The popover follows the link, so a scroll that carries the link out of
    // its pane would leave the notice over the pane's header or composer.
    // Such a scroll closes it, as it closes the bubble (`scrollMovesAnchor`),
    // and while this link's read runs keeps that read's failure from opening it.
    const onScroll = (e: Event) => { if (scrollMovesAnchor(e.target, anchorRef.current)) setDismissed(true) }
    window.addEventListener('scroll', onScroll, { capture: true, passive: true })
    return () => window.removeEventListener('scroll', onScroll, { capture: true })
  }, [watchScroll])
  const title = typeof query.data?.title === 'string' ? query.data.title : ''
  const text = title ? t('components.markdownRenderer.source_title_tip', { label, title }) : address
  const linkHandlers = linkTipHandlers(tipHandlers)
  // The two events that open the bubble also name the anchor the notice's
  // popover points at, so the link gains no wrapper element.
  const handlers: SourceTitleTipHandlers = {
    ...linkHandlers,
    onMouseEnter: (e) => { anchorRef.current = e.currentTarget; linkHandlers.onMouseEnter?.(e) },
    onFocus: (e) => { anchorRef.current = e.currentTarget; linkHandlers.onFocus?.(e) },
  }
  if (title) handlers['aria-describedby'] = descriptionId
  const failed = t('components.markdownRenderer.source_title_failed')
  return {
    handlers,
    bubble: (
      <>
        {title && <OverlayPortal><span id={descriptionId} className="sr-only">{text}</span></OverlayPortal>}
        {/* Keyed by its text: the bubble fits itself to the viewport when it
            mounts, and a title is longer than the address it replaces. */}
        <InstantTip key={text} tip={tip} className={`w-max max-w-[min(28rem,calc(100vw_-_1rem))] ${title ? 'break-words' : 'break-all'}`}>
          {text}
        </InstantTip>
        {asked !== null && (
          <Popover open={noticeOpen}>
            <PopoverAnchor virtualRef={anchorRef as RefObject<HTMLElement>} />
            <PopoverContent
              side="bottom"
              align="start"
              collisionPadding={8}
              aria-label={failed}
              className="w-[300px] max-w-[80vw]"
              onOpenAutoFocus={(e) => e.preventDefault()}
              onCloseAutoFocus={(e) => e.preventDefault()}
              onEscapeKeyDown={() => setDismissed(true)}
              onPointerDownOutside={() => setDismissed(true)}
              // A host row may open on click (a notification), and a click in a
              // portal still bubbles to it through React, so a click on the
              // notice stops here.
              onClick={(e) => e.stopPropagation()}
            >
              {/* No hand-off: this renderer also draws pull request comments, where
                  the thread's reply box holds an unsaved draft the navigation
                  would discard. */}
              <ErrorNotice
                impact="minor"
                testId="source-title-error"
                message={failed}
              />
            </PopoverContent>
          </Popover>
        )}
      </>
    ),
  }
}

/** A source link with its title bubble. `children` renders the anchor from the
 *  handlers it must spread; the bubble follows it. A separate component, so a
 *  plain link mounts no title query. */
export function SourceTitleTip({ url, label, address, children }: {
  url: string
  label: string
  address: string
  children: (handlers: SourceTitleTipHandlers) => React.ReactNode
}) {
  const { handlers, bubble } = useSourceTitleTip(url, label, address)
  return <>{children(handlers)}{bubble}</>
}
