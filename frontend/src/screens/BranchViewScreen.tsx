import React, { useCallback, useEffect, useMemo, useState } from 'react'
import { useParams, useNavigate } from 'react-router-dom'
import { PageWrapper } from '../components/layout/PageWrapper'
import { Button } from '../components/ui/Button'
import { ProposeActivityModal } from './ProposeActivityModal'
import { useTripContext } from '../context/TripContext'
import { useAuthContext } from '../context/AuthContext'
import {
  acceptProposal,
  castVote,
  getTrip,
  getTripProposals,
  reconcile,
  type ReconcileResult,
  type TripProposalRecord,
} from '../lib/api'
import type { ItineraryItem } from '../types/trip'
import { Users, Clock, XCircle, CheckCircle2, Bot, Sparkles, Check } from 'lucide-react'

const formatSlotTime = (slot?: ItineraryItem | null): string => {
  if (!slot) return ''
  const extractHHMM = (v?: string | null) => {
    if (!v) return ''
    const m = String(v).match(/(\d{2}:\d{2})/)
    return m ? m[1] : ''
  }
  const s = extractHHMM(slot.startsAt)
  const e = extractHHMM(slot.endsAt)
  if (s && e) return `${s}–${e}`
  return s || slot.timeSlot || ''
}

export const BranchViewScreen: React.FC = () => {
  const { trpId = 'trp_goa_2026', itmId } = useParams()
  const navigate = useNavigate()
  const { addToast, trip, setTrip } = useTripContext()
  const { getToken, currentUser } = useAuthContext()

  const [proposals, setProposals] = useState<TripProposalRecord[]>([])
  const [selectedDay, setSelectedDay] = useState<number>(1)
  const [selectedItmId, setSelectedItmId] = useState<string>('')
  const [isLoading, setIsLoading] = useState(true)
  const [isProposeOpen, setIsProposeOpen] = useState(false)
  const [isReconciling, setIsReconciling] = useState(false)
  const [votingPrpId, setVotingPrpId] = useState<string | null>(null)
  const [lockingPrpId, setLockingPrpId] = useState<string | null>(null)
  const [noCommentTarget, setNoCommentTarget] = useState<string | null>(null)
  const [noCommentText, setNoCommentText] = useState('')
  const [aiAnalysis, setAiAnalysis] = useState<ReconcileResult | null>(null)

  const loadData = useCallback(async () => {
    if (!trpId) return
    setIsLoading(true)
    try {
      const [tripData, proposalList] = await Promise.all([
        getTrip(trpId, getToken),
        getTripProposals(trpId, getToken).catch(() => []),
      ])
      if (tripData) setTrip(tripData)
      setProposals(proposalList || [])
    } catch {
      addToast('Could not load trip proposals', 'conflict')
    } finally {
      setIsLoading(false)
    }
  }, [trpId, getToken, setTrip, addToast])

  useEffect(() => {
    loadData()
  }, [loadData])

  const allItems: ItineraryItem[] = useMemo(() => {
    const raw = (trip?.itinerary?.items || trip?.items || []) as ItineraryItem[]
    const toMins = (v?: string | null) => {
      if (!v) return 24 * 60
      const m = String(v).match(/(\d{2}):(\d{2})/)
      return m ? parseInt(m[1], 10) * 60 + parseInt(m[2], 10) : 24 * 60
    }
    return [...raw].sort((a, b) => {
      if (a.dayIndex !== b.dayIndex) return a.dayIndex - b.dayIndex
      const startDiff = toMins(a.startsAt || a.timeSlot) - toMins(b.startsAt || b.timeSlot)
      if (startDiff !== 0) return startDiff
      const endDiff = toMins(a.endsAt) - toMins(b.endsAt)
      if (endDiff !== 0) return endDiff
      return (a.sortOrder || 0) - (b.sortOrder || 0)
    })
  }, [trip])

  // Choose initial slot cleanly (URL param if valid -> first slot with proposals -> first slot)
  useEffect(() => {
    if (allItems.length === 0) return
    if (selectedItmId && allItems.some((i) => i.itmId === selectedItmId)) return

    const urlMatch = itmId && allItems.find((i) => i.itmId === itmId)
    if (urlMatch) {
      setSelectedDay(urlMatch.dayIndex || 1)
      setSelectedItmId(urlMatch.itmId)
      return
    }

    const withProposal = allItems.find((i) => proposals.some((p) => p.itmId === i.itmId))
    const chosen = withProposal || allItems[0]
    if (chosen) {
      setSelectedDay(chosen.dayIndex || 1)
      setSelectedItmId(chosen.itmId)
    }
  }, [allItems, itmId, proposals, selectedItmId])

  const dayNumbers = useMemo(() => {
    const daysSet = new Set<number>()
    allItems.forEach((it) => daysSet.add(it.dayIndex || 1))
    if (daysSet.size === 0) return [1]
    return Array.from(daysSet).sort((a, b) => a - b)
  }, [allItems])

  const daySlots = useMemo(
    () => allItems.filter((it) => (it.dayIndex || 1) === selectedDay),
    [allItems, selectedDay]
  )

  const selectedSlot = useMemo(
    () => allItems.find((it) => it.itmId === selectedItmId) || daySlots[0] || null,
    [allItems, selectedItmId, daySlots]
  )

  const slotProposals = useMemo(() => {
    if (!selectedSlot) return []
    return proposals.filter((p) => p.itmId === selectedSlot.itmId)
  }, [proposals, selectedSlot])

  const handleSelectDay = (dayNum: number) => {
    setSelectedDay(dayNum)
    const firstOnDay = allItems.find((i) => (i.dayIndex || 1) === dayNum)
    if (firstOnDay) {
      setSelectedItmId(firstOnDay.itmId)
      setAiAnalysis(null)
    }
  }

  const handleVote = async (prpId: string, vote: 'yes' | 'no', comment: string | null = null) => {
    if (!currentUser?.usrId) {
      addToast('Please log in to cast your vote.', 'conflict')
      return
    }
    if (vote === 'no' && comment === null) {
      setNoCommentTarget(prpId)
      setNoCommentText('')
      return
    }

    setVotingPrpId(prpId)
    try {
      const res = await castVote(
        {
          prpId,
          usrId: currentUser.usrId,
          value: vote,
          comment,
        },
        getToken
      )
      setNoCommentTarget(null)
      setNoCommentText('')
      if (res?.unanimous_fast_path) {
        addToast('Unanimous YES! Activity confirmed into the trip plan.', 'success')
      } else {
        addToast(`Vote recorded (${vote.toUpperCase()})`, 'success')
      }
      await loadData()
    } catch (err: any) {
      addToast(err?.message || 'Failed to record vote', 'conflict')
    } finally {
      setVotingPrpId(null)
    }
  }

  const handleAskAiConcierge = async () => {
    if (!selectedSlot) {
      addToast('Add at least one itinerary activity in Plan first.', 'conflict')
      return
    }
    setIsReconciling(true)
    try {
      const latestProposal = slotProposals.find((p) => !p.isAiSuggestion) || slotProposals[0]
      const res = await reconcile(
        {
          prpId: latestProposal?.prpId,
          itmId: selectedSlot.itmId,
          usrId: currentUser?.usrId,
        },
        getToken
      )
      setAiAnalysis(res)
      addToast('AI Concierge generated a compromise option for voting!', 'success')
      await loadData()
    } catch (err: any) {
      addToast(err?.message || 'Could not reach AI Concierge', 'conflict')
    } finally {
      setIsReconciling(false)
    }
  }

  const handleLockIn = async (proposalId: string) => {
    if (!selectedSlot) return
    setLockingPrpId(proposalId)
    try {
      await acceptProposal(
        {
          itmId: selectedSlot.itmId,
          proposalId,
          usrId: currentUser?.usrId,
        },
        getToken
      )
      addToast('Option confirmed and updated in your Plan!', 'success')
      await loadData()
    } catch (err: any) {
      addToast(err?.message || 'Could not confirm this option', 'conflict')
    } finally {
      setLockingPrpId(null)
    }
  }

  const initialTitle = selectedSlot?.initialPlan?.title || selectedSlot?.title || ''

  // Compute live AI Concierge summary from real slot + proposals + votes
  const liveSummary = useMemo(() => {
    if (aiAnalysis?.whatHappened) {
      return {
        round: aiAnalysis.round || 1,
        whatHappened: aiAnalysis.whatHappened,
        concernsRemain: aiAnalysis.concernsRemain || 'Review the compromise option above and cast your vote.',
        recommendation: aiAnalysis.recommendation || 'Vote Yes/No on the AI Suggestion card above.',
      }
    }

    const totalVotes = slotProposals.reduce((acc, p) => acc + p.yesVotes + p.noVotes, 0)
    const noReasons = slotProposals
      .flatMap((p) => p.votes)
      .filter((v) => v.value === 'no' && v.comment)
      .map((v) => v.comment)

    if (!selectedSlot) {
      return {
        round: 1,
        whatHappened: 'No itinerary slots exist yet for this trip.',
        concernsRemain: 'Add activities in Plan first so members can propose alternatives and vote.',
        recommendation: 'Go to Edit Plan to add Day 1 activities.',
      }
    }

    if (slotProposals.length === 0) {
      return {
        round: 1,
        whatHappened: `Currently showing "${initialTitle}" with no alternative proposals yet.`,
        concernsRemain: 'All members have not proposed any changes for this slot.',
        recommendation: 'Click "+ Propose Activity" to suggest an alternative, or ask AI Concierge for a flexible compromise.',
      }
    }

    const latest = slotProposals[slotProposals.length - 1]
    return {
      round: selectedSlot.currentRound || 1,
      whatHappened: `${slotProposals.length} proposal(s) submitted for "${initialTitle}" (including "${latest.title}"). ${totalVotes} total vote(s) cast so far.`,
      concernsRemain:
        noReasons.length > 0
          ? `Objections raised: ${noReasons.join('; ')}`
          : latest.rationale || 'Members are evaluating distance, cost, and preferences across options.',
      recommendation:
        'Cast Yes/No votes on the options above, or click "Ask AI Concierge to Resolve" to synthesize a compromise option.',
    }
  }, [aiAnalysis, selectedSlot, slotProposals, initialTitle])

  const memberCount = trip?.members?.length || 1
  const tripTitle = trip?.title || 'Propose & Resolve'
  const activeTimerClose = slotProposals.find((p) => p.closesAt && p.status === 'open')?.closesAt

  return (
    <PageWrapper trpId={trpId} tripTitle={tripTitle}>
      <div className="flex flex-col gap-6 max-w-5xl mx-auto">
        {/* Header Title */}
        <div className="text-center flex flex-col gap-1">
          <h1 className="font-serif text-3xl font-bold text-ink">{tripTitle}</h1>
          <p className="font-mono text-xs text-slate">
            {selectedSlot
              ? `Day ${selectedSlot.dayIndex}: ${initialTitle}${formatSlotTime(selectedSlot) ? ` • ${formatSlotTime(selectedSlot)}` : ''}`
              : 'No activities yet'}{' '}
            • {memberCount} {memberCount === 1 ? 'member' : 'members'}
          </p>
        </div>

        {/* Day Navigation Bar */}
        <div className="flex items-center justify-between border-b border-slate-light pb-2 gap-4">
          <div className="flex items-center gap-3 overflow-x-auto">
            {dayNumbers.map((dayNum) => (
              <button
                key={dayNum}
                type="button"
                onClick={() => handleSelectDay(dayNum)}
                className={`font-mono text-xs pb-1 transition-all shrink-0 ${
                  selectedDay === dayNum
                    ? 'font-bold text-route border-b-2 border-route'
                    : 'text-slate hover:text-ink'
                }`}
              >
                Day {dayNum}
              </button>
            ))}
          </div>

          <button
            type="button"
            onClick={() => navigate(`/trips/${trpId}`)}
            className="font-mono text-xs text-route font-bold hover:underline shrink-0"
          >
            &larr; Back to Plan
          </button>
        </div>

        {/* Slot Selector Pills (for the active day) */}
        {daySlots.length > 0 && (
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-mono text-[11px] text-slate font-semibold uppercase mr-1">
              Time Slot:
            </span>
            {daySlots.map((slot) => {
              const count = proposals.filter((p) => p.itmId === slot.itmId).length
              const isActive = selectedSlot?.itmId === slot.itmId
              return (
                <button
                  key={slot.itmId}
                  type="button"
                  onClick={() => {
                    setSelectedItmId(slot.itmId)
                    setAiAnalysis(null)
                  }}
                  className={`px-3 py-1.5 rounded-full font-mono text-xs transition-all border flex items-center gap-1.5 ${
                    isActive
                      ? 'bg-route text-card border-route font-bold shadow-xs'
                      : 'bg-paper text-ink border-slate-light hover:border-route'
                  }`}
                >
                  <span>{formatSlotTime(slot) ? `${formatSlotTime(slot)} ` : ''}{slot.initialPlan?.title || slot.title}</span>
                  {count > 0 && (
                    <span
                      className={`px-1.5 py-0.2 rounded-full text-[10px] font-bold ${
                        isActive ? 'bg-card text-route' : 'bg-route/15 text-route'
                      }`}
                    >
                      {count}
                    </span>
                  )}
                </button>
              )
            })}
          </div>
        )}

        {/* Live Voting Status Bar */}
        <div className="bg-paper border border-slate-light rounded-[10px] p-3.5 flex flex-col sm:flex-row items-center justify-between gap-3 shadow-xs">
          <div className="flex items-center gap-2 font-mono text-xs text-slate">
            <Users className="w-4 h-4 text-slate" />
            <span>
              {slotProposals.length > 0
                ? `${slotProposals.length} option(s) proposed for "${selectedSlot?.title || 'this slot'}" — vote Yes or No below`
                : `No alternatives proposed yet for "${selectedSlot?.title || 'this slot'}"`}
            </span>
          </div>
          <div className="bg-amber-100 border border-amber-300 text-amber-900 font-mono text-xs font-bold px-3 py-1 rounded-full flex items-center gap-1">
            <Clock className="w-3.5 h-3.5 text-amber-700" />
            <span>
              {activeTimerClose
                ? `Dissent timer active (ends ${new Date(activeTimerClose).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })})`
                : `Round ${liveSummary.round} • ${trip?.mode || 'Mode NA'}`}
            </span>
          </div>
        </div>

        {/* Resolution Options Header */}
        <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
          <div>
            <h2 className="font-serif text-xl font-bold text-ink">
              Round {liveSummary.round} — Resolution Options
            </h2>
            <p className="font-mono text-xs text-slate">
              Compare the initial plan, member proposals, and AI Concierge compromises
            </p>
          </div>

          <Button
            onClick={() => setIsProposeOpen(true)}
            disabled={allItems.length === 0}
            className="text-xs py-1.5 px-3 min-h-[36px]"
          >
            + Propose Activity
          </Button>
        </div>

        {isLoading ? (
          <div className="p-10 text-center font-mono text-xs text-slate animate-pulse">
            Loading proposals and votes...
          </div>
        ) : !selectedSlot ? (
          <div className="bg-card border border-slate-light rounded-[12px] p-8 text-center flex flex-col items-center gap-3">
            <p className="font-serif text-lg font-bold text-ink">No itinerary slots found</p>
            <p className="font-sans text-xs text-slate">
              Add activities to your trip in the Plan tab first, then propose alternatives and vote here.
            </p>
            <Button onClick={() => navigate(`/create-trip?trpId=${trpId}`)} className="text-xs">
              Add Activities in Plan
            </Button>
          </div>
        ) : (
          /* Side-by-Side Resolution Options Cards */
          <div className="grid grid-cols-1 md:grid-cols-3 gap-6">
            {/* 1. Initial Plan Card */}
            <div className="bg-card border border-slate-light rounded-[12px] overflow-hidden shadow-xs flex flex-col justify-between">
              <div className="p-5 flex flex-col gap-3">
                <div className="flex items-center justify-between gap-2">
                  <span className="bg-ink text-card font-mono text-[9px] font-bold px-2 py-0.5 rounded">
                    INITIAL PLAN
                  </span>
                  <span className="font-mono text-[11px] text-slate">
                    {formatSlotTime(selectedSlot)}
                  </span>
                </div>

                <h3 className="font-serif text-lg font-bold text-ink">
                  {selectedSlot.initialPlan?.title || selectedSlot.title}
                </h3>

                <div>
                  <span className="font-mono text-[10px] text-slate font-bold uppercase block mb-0.5">
                    PLAN DETAILS:
                  </span>
                  <p className="font-sans text-xs text-slate leading-relaxed">
                    {(selectedSlot.initialPlan?.description !== undefined
                      ? selectedSlot.initialPlan.description
                      : selectedSlot.description) || 'Current scheduled activity for this time slot.'}
                  </p>
                </div>

                <div className="font-mono text-xs text-slate pt-2 border-t border-slate-light/60">
                  Est. Cost:{' '}
                  <strong className="text-ink">
                    ₹{selectedSlot.initialPlan?.cost || selectedSlot.cost || '0.00'}
                  </strong>
                </div>
              </div>

              <div className="p-4 pt-0">
                <span className="block text-center py-2 rounded-[8px] bg-paper border border-slate-light font-mono text-[11px] text-slate">
                  Status: {(selectedSlot.slotStatus || 'EMPTY').toUpperCase()}
                </span>
              </div>
            </div>

            {/* 2. Real Member Proposals & AI Suggestions */}
            {slotProposals.map((prop) => {
              const myVote = currentUser?.usrId
                ? prop.votes.find((v) => v.userId === currentUser.usrId)?.value
                : undefined
              const isConfirmed = prop.status === 'accepted'
              const isAskingNoReason = noCommentTarget === prop.prpId

              return (
                <div
                  key={prop.prpId}
                  className={`bg-card border rounded-[12px] overflow-hidden shadow-xs flex flex-col justify-between transition-all ${
                    isConfirmed ? 'border-emerald-500 ring-1 ring-emerald-400' : 'border-slate-light hover:border-route'
                  }`}
                >
                  <div className="p-5 flex flex-col gap-3">
                    <div className="flex items-center justify-between gap-2">
                      <span
                        className={`font-mono text-[9px] font-bold px-2 py-0.5 rounded ${
                          prop.isAiSuggestion
                            ? 'bg-route text-card'
                            : 'bg-amber-700 text-white'
                        }`}
                      >
                        {prop.isAiSuggestion ? 'AI SUGGESTION' : 'MEMBER PROPOSAL'}
                      </span>
                      <span className="font-mono text-[10px] text-slate truncate">
                        by {prop.proposedByName}
                      </span>
                    </div>

                    <h3 className="font-serif text-lg font-bold text-ink">{prop.title}</h3>

                    <div>
                      <span className="font-mono text-[10px] text-slate font-bold uppercase block mb-0.5">
                        {prop.isAiSuggestion ? 'AI COMPROMISE:' : 'WHY THIS PLAN:'}
                      </span>
                      <p className="font-sans text-xs text-slate leading-relaxed">
                        {prop.rationale || 'Proposed alternative for this time slot.'}
                      </p>
                    </div>

                    <div className="font-mono text-xs text-slate flex items-center justify-between pt-2 border-t border-slate-light/60">
                      <span>
                        Cost: <strong className="text-ink">₹{prop.costDelta.toFixed(2)}</strong>
                      </span>
                      <span>
                        <strong className="text-emerald-700">{prop.yesVotes} Yes</strong> •{' '}
                        <strong className="text-clay">{prop.noVotes} No</strong>
                      </span>
                    </div>
                  </div>

                  {/* Vote Buttons + Dissent Reason + Lock-in */}
                  <div className="p-4 pt-0 flex flex-col gap-2">
                    {isAskingNoReason && (
                      <div className="bg-paper border border-slate-light rounded-[8px] p-2.5 flex flex-col gap-2">
                        <input
                          type="text"
                          value={noCommentText}
                          onChange={(e) => setNoCommentText(e.target.value)}
                          placeholder="Reason for voting No (helps AI Concierge)..."
                          className="bg-card border border-slate-light rounded-[6px] px-2.5 py-1.5 text-xs text-ink outline-none focus:border-route"
                        />
                        <div className="flex gap-2">
                          <button
                            type="button"
                            onClick={() => setNoCommentTarget(null)}
                            className="flex-1 py-1 text-[11px] font-mono text-slate border border-slate-light rounded-[6px]"
                          >
                            Cancel
                          </button>
                          <button
                            type="button"
                            disabled={votingPrpId === prop.prpId}
                            onClick={() =>
                              handleVote(prop.prpId, 'no', noCommentText.trim() || 'Prefers another option')
                            }
                            className="flex-1 py-1 text-[11px] font-mono font-bold bg-clay text-card rounded-[6px]"
                          >
                            Submit No
                          </button>
                        </div>
                      </div>
                    )}

                    <div className="flex gap-2">
                      <button
                        type="button"
                        disabled={votingPrpId === prop.prpId}
                        onClick={() => handleVote(prop.prpId, 'no')}
                        className={`flex-1 py-1.5 rounded-[8px] font-mono text-xs font-bold transition-all border flex items-center justify-center gap-1 ${
                          myVote === 'no'
                            ? 'bg-clay text-card border-clay shadow-xs'
                            : 'bg-paper text-clay border-clay/30 hover:bg-clay/10'
                        }`}
                      >
                        <XCircle className="w-3.5 h-3.5" />
                        No
                      </button>
                      <button
                        type="button"
                        disabled={votingPrpId === prop.prpId}
                        onClick={() => handleVote(prop.prpId, 'yes')}
                        className={`flex-1 py-1.5 rounded-[8px] font-mono text-xs font-bold transition-all border flex items-center justify-center gap-1 ${
                          myVote === 'yes'
                            ? 'bg-emerald-700 text-card border-emerald-700 shadow-xs'
                            : 'bg-paper text-emerald-700 border-emerald-700/30 hover:bg-emerald-50'
                        }`}
                      >
                        <CheckCircle2 className="w-3.5 h-3.5" />
                        Yes
                      </button>
                    </div>

                    {isConfirmed ? (
                      <div className="text-center py-1.5 rounded-[8px] bg-emerald-50 border border-emerald-200 text-emerald-800 font-mono text-[11px] font-bold flex items-center justify-center gap-1">
                        <Check className="w-3.5 h-3.5" />
                        Confirmed into Plan
                      </div>
                    ) : (
                      <button
                        type="button"
                        disabled={lockingPrpId === prop.prpId}
                        onClick={() => handleLockIn(prop.prpId)}
                        className="w-full py-1.5 rounded-[8px] bg-paper border border-slate-light hover:border-route font-mono text-[11px] font-semibold text-ink transition-all"
                      >
                        {lockingPrpId === prop.prpId ? 'Confirming...' : 'Lock In This Option'}
                      </button>
                    )}
                  </div>
                </div>
              )
            })}
          </div>
        )}

        {/* AI Concierge Panel */}
        <div className="bg-paper border border-slate-light rounded-[12px] p-6 shadow-xs flex flex-col gap-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-2">
              <span className="w-6 h-6 rounded-full bg-route text-card font-mono text-xs font-bold flex items-center justify-center">
                <Bot className="w-3.5 h-3.5 text-card" />
              </span>
              <h3 className="font-serif text-base font-bold text-ink">
                AI Concierge — Round {liveSummary.round} Consensus Resolution
              </h3>
            </div>

            <Button
              type="button"
              onClick={handleAskAiConcierge}
              disabled={isReconciling || !selectedSlot}
              className="text-xs py-1.5 px-3.5 flex items-center gap-1.5"
            >
              <Sparkles className="w-3.5 h-3.5" />
              <span>{isReconciling ? 'Synthesizing...' : 'Ask AI Concierge to Resolve'}</span>
            </Button>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-3 gap-4 font-sans text-xs text-slate">
            <div className="flex flex-col gap-1 p-3 bg-card rounded-[8px] border border-slate-light">
              <span className="font-mono text-[10px] font-bold text-ink uppercase">
                WHAT HAPPENED
              </span>
              <p>{liveSummary.whatHappened}</p>
            </div>

            <div className="flex flex-col gap-1 p-3 bg-card rounded-[8px] border border-slate-light">
              <span className="font-mono text-[10px] font-bold text-ink uppercase">
                WHAT CONCERNS REMAIN
              </span>
              <p>{liveSummary.concernsRemain}</p>
            </div>

            <div className="flex flex-col gap-1 p-3 bg-card rounded-[8px] border border-slate-light">
              <span className="font-mono text-[10px] font-bold text-ink uppercase">
                WHAT I RECOMMEND NEXT
              </span>
              <p>{liveSummary.recommendation}</p>
            </div>
          </div>
        </div>
      </div>

      <ProposeActivityModal
        isOpen={isProposeOpen}
        onClose={() => setIsProposeOpen(false)}
        trpId={trpId}
        itmId={selectedSlot?.itmId}
        slotOptions={allItems.map((it) => ({
          itmId: it.itmId,
          title: it.title,
          dayIndex: it.dayIndex,
        }))}
        onSuccess={() => {
          loadData()
        }}
      />
    </PageWrapper>
  )
}
