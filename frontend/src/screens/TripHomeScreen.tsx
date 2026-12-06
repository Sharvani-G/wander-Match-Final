import React, { useEffect, useState } from 'react'
import { useParams, useNavigate } from 'react-router-dom'
import { PageWrapper } from '../components/layout/PageWrapper'
import { Button } from '../components/ui/Button'
import { Modal } from '../components/ui/Modal'
import { VoteModal } from './VoteModal'
import { ProposeActivityModal } from './ProposeActivityModal'
import type { ItineraryItem } from '../types/trip'
import { useTripContext } from '../context/TripContext'
import { getTrip, getJoinRequests, approveJoinRequest, rejectJoinRequest, updateTrip, exitTrip, deleteTrip } from '../lib/api'
import { useAuthContext } from '../context/AuthContext'
import { UserCheck, UserX, Clock, Users, Copy, KeyRound, Compass, Edit3, Pencil, LogOut, Trash2 } from 'lucide-react'

export const TripHomeScreen: React.FC = () => {
  const { trpId = 'trp_goa_2026' } = useParams()
  const navigate = useNavigate()
  const { addToast, trip, setTrip } = useTripContext()
  const { getToken } = useAuthContext()

  const [activeSlot, setActiveSlot] = useState<ItineraryItem | null>(null)
  const [isVoteOpen, setIsVoteOpen] = useState(false)
  const [isProposeOpen, setIsProposeOpen] = useState(false)
  const [selectedDayTab, setSelectedDayTab] = useState<number | 'Requests'>(1)
  const [pendingRequests, setPendingRequests] = useState<any[]>([])

  const [isEditingTitle, setIsEditingTitle] = useState(false)
  const [editedTitle, setEditedTitle] = useState(trip?.title || '')
  const [confirmAction, setConfirmAction] = useState<'exit' | 'delete' | null>(null)
  const [isProcessingTripAction, setIsProcessingTripAction] = useState(false)

  useEffect(() => {
    if (trip?.title) setEditedTitle(trip.title)
  }, [trip?.title])

  const handleSaveTitle = async () => {
    if (!editedTitle.trim()) return
    setIsEditingTitle(false)
    try {
      await updateTrip(trpId, { title: editedTitle.trim() }, getToken)
      if (trip) setTrip({ ...trip, title: editedTitle.trim() })
      addToast('Trip title updated!', 'success')
    } catch {
      if (trip) setTrip({ ...trip, title: editedTitle.trim() })
    }
  }

  const allItems: ItineraryItem[] = (trip?.itinerary?.items || trip?.items || []) as any[]

  const dayNumbers: number[] = React.useMemo(() => {
    let dayCount = 3
    if (trip?.startDate && trip?.endDate) {
      const [sY, sM, sD] = trip.startDate.split('-').map(Number)
      const [eY, eM, eD] = trip.endDate.split('-').map(Number)
      if (sY && sM && sD && eY && eM && eD) {
        const diff = Math.round((Date.UTC(eY, eM - 1, eD) - Date.UTC(sY, sM - 1, sD)) / (1000 * 3600 * 24)) + 1
        dayCount = Math.max(1, Math.min(30, diff))
      }
    }
    const maxItemDay = allItems.reduce((mx, item: any) => Math.max(mx, item.dayIndex || 1), 1)
    const finalCount = Math.max(dayCount, maxItemDay)
    return Array.from({ length: finalCount }, (_, i) => i + 1)
  }, [trip?.startDate, trip?.endDate, allItems])

  const getCurrentDayItems = (): ItineraryItem[] => {
    const dayIdx = typeof selectedDayTab === 'number' ? selectedDayTab : 1
    const toMins = (v?: string | null) => {
      if (!v) return 24 * 60
      const m = String(v).match(/(\d{2}):(\d{2})/)
      return m ? parseInt(m[1], 10) * 60 + parseInt(m[2], 10) : 24 * 60
    }
    return allItems
      .filter((item: any) => item.dayIndex === dayIdx)
      .sort((a: any, b: any) => {
        const startDiff = toMins(a.startsAt || a.timeSlot) - toMins(b.startsAt || b.timeSlot)
        if (startDiff !== 0) return startDiff
        const endDiff = toMins(a.endsAt) - toMins(b.endsAt)
        if (endDiff !== 0) return endDiff
        return (a.sortOrder || 0) - (b.sortOrder || 0)
      })
  }

  const formatSlotTime = (slot: any): string => {
    const extractHHMM = (v?: string | null) => {
      if (!v) return ''
      const m = String(v).match(/(\d{2}:\d{2})/)
      return m ? m[1] : ''
    }
    const s = extractHHMM(slot.startsAt)
    const e = extractHHMM(slot.endsAt)
    if (s && e) return `${s}–${e}`
    if (s) return s
    return slot.timeSlot || '09:00'
  }

  const loadRequests = async () => {
    try {
      const reqs = await getJoinRequests(trpId, getToken)
      setPendingRequests(reqs.filter((r) => r.status === 'pending'))
    } catch (e) {
      // ignore
    }
  }

  useEffect(() => {
    if (!trpId) return
    getTrip(trpId, getToken)
      .then((t) => {
        if (t) setTrip(t)
      })
      .catch(() => null)

    loadRequests()
  }, [trpId, getToken, setTrip])

  const handleApprove = async (reqId: string) => {
    try {
      await approveJoinRequest(trpId, reqId, getToken)
      addToast('Join request approved! Member added.', 'success')
      loadRequests()
      getTrip(trpId, getToken).then((t) => t && setTrip(t))
    } catch (e: any) {
      addToast(e.message || 'Failed to approve request', 'error')
    }
  }

  const handleReject = async (reqId: string) => {
    try {
      await rejectJoinRequest(trpId, reqId, getToken)
      addToast('Join request declined.', 'info')
      loadRequests()
    } catch (e: any) {
      addToast(e.message || 'Failed to reject request', 'error')
    }
  }

  const handleProposalSuccess = (targetItmId?: string) => {
    getTrip(trpId, getToken)
      .then((t) => {
        if (t) setTrip(t)
      })
      .catch(() => null)
    if (targetItmId) {
      navigate(`/trips/${trpId}/branches/${targetItmId}`)
    }
  }

  const currentMode = trip?.mode || 'Mode NA'
  const { user, currentUser } = useAuthContext()
  const activeUid = currentUser?.usrId || user?.usrId
  const isOwner = Boolean(
    activeUid && (trip?.ownerId === activeUid || trip?.ownerUserId === activeUid)
  )
  const canEdit = currentMode === 'Mode NA' || isOwner

  const handleConfirmTripAction = async () => {
    if (!confirmAction || !trpId) return
    setIsProcessingTripAction(true)
    try {
      if (confirmAction === 'delete') {
        await deleteTrip(trpId, getToken)
        addToast(`Deleted trip "${trip?.title || trpId}".`, 'success')
      } else {
        const res = await exitTrip(trpId, getToken)
        addToast(
          res.deletedTrip
            ? `Exited and deleted "${trip?.title || trpId}".`
            : `Exited trip "${trip?.title || trpId}".`,
          'info'
        )
      }
      setTrip(null)
      setConfirmAction(null)
      navigate('/trips')
    } catch (e: any) {
      addToast(e?.message || `Failed to ${confirmAction} trip`, 'conflict')
    } finally {
      setIsProcessingTripAction(false)
    }
  }

  return (
    <PageWrapper trpId={trpId} tripTitle={trip?.title || 'Trip Details'}>
      <div className="flex flex-col gap-6 max-w-4xl mx-auto">
        {/* Governance Mode Pill & Admin Indicator */}
        <div className="flex flex-col gap-3 bg-card border border-slate-light p-3.5 px-4 rounded-[10px] shadow-xs">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2">
              <span className="font-mono text-xs font-bold text-slate">Governance Mode:</span>
              <span
                className={`px-3 py-0.5 rounded-full text-xs font-mono font-bold ${currentMode === 'Mode A'
                    ? 'bg-emerald-100 text-emerald-900 border border-emerald-300'
                    : 'bg-blue-100 text-blue-900 border border-blue-300'
                  }`}
              >
                {currentMode === 'Mode A'
                  ? 'Mode A (Admin-Led: Owner Decides)'
                  : 'Mode NA (Collaborative: Group Voting & AI Consensus)'}
              </span>
            </div>

            <span className="font-mono text-xs text-slate">
              Role: <strong className="text-route">{isOwner ? 'Owner (Admin)' : 'Member'}</strong>
            </span>
          </div>

          {/* Persistent Trip Share Code Banner */}
          <div className="flex flex-wrap items-center justify-between bg-paper border border-slate-light p-2 px-3 rounded-[8px] text-xs font-mono">
            <div className="flex items-center gap-2">
              <KeyRound className="w-3.5 h-3.5 text-amber-600 shrink-0" />
              <span className="text-slate">Team Access Code:</span>
              <span className="font-bold text-ink bg-card px-2 py-0.5 rounded border border-slate-light">{trpId}</span>
            </div>
            <div className="flex items-center gap-2 flex-wrap">
              <button
                type="button"
                onClick={() => {
                  navigator.clipboard.writeText(trpId)
                  addToast(`Trip code "${trpId}" copied! Share with team members to join.`, 'info')
                }}
                className="text-route font-bold hover:underline flex items-center gap-1 bg-route/10 px-2.5 py-1 rounded text-[11px]"
              >
                <Copy className="w-3 h-3" />
                <span>Copy Code</span>
              </button>
              <button
                type="button"
                onClick={() => setConfirmAction('exit')}
                className="text-slate hover:text-amber-800 border border-slate-light hover:border-amber-400 bg-card flex items-center gap-1 px-2.5 py-1 rounded text-[11px] font-bold transition-colors"
              >
                <LogOut className="w-3 h-3" />
                <span>Exit Trip</span>
              </button>
              {isOwner && (
                <button
                  type="button"
                  onClick={() => setConfirmAction('delete')}
                  className="text-rose-700 hover:bg-rose-100 border border-rose-200 bg-rose-50 flex items-center gap-1 px-2.5 py-1 rounded text-[11px] font-bold transition-colors"
                >
                  <Trash2 className="w-3 h-3" />
                  <span>Delete Trip</span>
                </button>
              )}
            </div>
          </div>
        </div>

        {/* Header Title with inline pencil edit */}
        <div className="text-center flex flex-col items-center gap-1">
          {isEditingTitle && canEdit ? (
            <div className="flex items-center gap-2">
              <input
                type="text"
                value={editedTitle}
                onChange={(e) => setEditedTitle(e.target.value)}
                onKeyDown={(e) => e.key === 'Enter' && handleSaveTitle()}
                onBlur={handleSaveTitle}
                autoFocus
                className="font-serif text-2xl sm:text-3xl font-bold text-ink bg-paper border-b-2 border-route outline-none text-center px-2 py-0.5"
              />
              <button
                type="button"
                onClick={handleSaveTitle}
                className="text-xs text-route font-mono font-bold hover:underline"
              >
                Save
              </button>
            </div>
          ) : (
            <div
              className="flex items-center justify-center gap-2 group cursor-pointer"
              onClick={() => canEdit && setIsEditingTitle(true)}
              title={canEdit ? 'Click to edit title' : ''}
            >
              <h1 className="font-serif text-3xl sm:text-4xl font-bold text-ink">
                {trip?.title || editedTitle || 'Trip Details'}
              </h1>
              {canEdit && (
                <button
                  type="button"
                  onClick={(e) => {
                    e.stopPropagation()
                    setIsEditingTitle(true)
                  }}
                  className="text-slate/60 hover:text-route transition-colors p-1"
                  title="Click to edit title"
                >
                  <Pencil className="w-4 h-4" />
                </button>
              )}
            </div>
          )}
          <p className="font-mono text-xs text-slate">
            {trip?.startDate && trip?.endDate ? `${trip.startDate} to ${trip.endDate}` : 'Dates TBD'} • {trip?.members?.length || 1} members
          </p>
        </div>

        {/* Day Tabs + Admin Requests Tab */}
        <div className="flex items-center justify-between gap-3 border-b border-slate-light pb-2">
          <div className="flex items-center gap-2 overflow-x-auto flex-1 py-0.5">
            {dayNumbers.map((dayNum) => (
              <button
                key={dayNum}
                type="button"
                onClick={() => setSelectedDayTab(dayNum)}
                className={`px-4 py-2 font-mono text-xs font-semibold rounded-[8px] transition-all shrink-0 ${selectedDayTab === dayNum
                    ? 'bg-route text-card shadow-xs'
                    : 'text-slate hover:text-ink hover:bg-slate-light/20'
                  }`}
              >
                Day {dayNum}
              </button>
            ))}

            {currentMode === 'Mode A' && pendingRequests.length > 0 && (
              <button
                type="button"
                onClick={() => setSelectedDayTab('Requests')}
                className={`px-4 py-2 font-mono text-xs font-semibold rounded-[8px] transition-all flex items-center gap-1.5 shrink-0 ${selectedDayTab === 'Requests'
                    ? 'bg-amber-600 text-white shadow-xs'
                    : 'bg-amber-100 text-amber-900 hover:bg-amber-200'
                  }`}
              >
                <Users className="w-3.5 h-3.5" />
                <span>Requests</span>
                <span className="px-1.5 py-0.2 rounded-full text-[10px] font-bold bg-amber-700 text-white">
                  {pendingRequests.length}
                </span>
              </button>
            )}
          </div>

          {canEdit && (
            <Button
              variant="secondary"
              onClick={() => navigate(`/create-trip?trpId=${trpId}`)}
              className="text-xs py-1.5 px-3 shrink-0 flex items-center gap-1.5"
            >
              <Edit3 className="w-3.5 h-3.5" />
              <span>Edit Plan</span>
            </Button>
          )}
        </div>

        {/* Pending Requests View for Owner */}
        {selectedDayTab === 'Requests' ? (
          <div className="flex flex-col gap-4 bg-card border border-slate-light p-6 rounded-[12px] shadow-xs">
            <h3 className="font-serif text-xl font-bold text-ink flex items-center gap-2">
              <Clock className="w-5 h-5 text-amber-600" />
              Pending Join Requests ({pendingRequests.length})
            </h3>
            <p className="font-sans text-xs text-slate">
              As the trip owner of this Mode A trip, approve or decline requests from users wanting to join your trip.
            </p>

            <div className="flex flex-col gap-3 mt-2">
              {pendingRequests.map((req) => (
                <div
                  key={req.requestId}
                  className="p-4 bg-paper border border-slate-light rounded-[10px] flex items-center justify-between gap-4"
                >
                  <div className="flex flex-col gap-0.5">
                    <h4 className="font-sans text-sm font-bold text-ink">
                      {req.displayName || req.userId || 'Traveler'}
                    </h4>
                    <p className="font-sans text-xs text-slate italic">
                      "{req.message || 'Wants to join your trip!'}"
                    </p>
                    <span className="font-mono text-[10px] text-slate/70">
                      User ID: {req.userId}
                    </span>
                  </div>

                  <div className="flex items-center gap-2">
                    <Button
                      variant="secondary"
                      onClick={() => handleReject(req.requestId)}
                      className="py-1.5 px-3 text-xs border-red-200 text-red-700 hover:bg-red-50"
                    >
                      <UserX className="w-3.5 h-3.5 mr-1" />
                      Reject
                    </Button>
                    <Button
                      onClick={() => handleApprove(req.requestId)}
                      className="py-1.5 px-3 text-xs bg-emerald-600 hover:bg-emerald-700 text-white"
                    >
                      <UserCheck className="w-3.5 h-3.5 mr-1" />
                      Approve
                    </Button>
                  </div>
                </div>
              ))}
            </div>
          </div>
        ) : (
          /* Vertical Timeline Stream */
          getCurrentDayItems().length === 0 ? (
            <div className="bg-card border border-slate-light/80 rounded-[12px] p-8 text-center flex flex-col items-center justify-center gap-3 my-4">
              <div className="w-12 h-12 rounded-full bg-amber-500/10 flex items-center justify-center text-amber-700">
                <Compass className="w-6 h-6" />
              </div>
              <h4 className="font-serif font-bold text-lg text-ink">No activities planned yet for this day</h4>
              <p className="text-slate text-xs max-w-sm">
                {trip?.status === 'draft'
                  ? 'This trip is currently saved as a draft. Click below to continue editing your itinerary.'
                  : 'Add an activity or submit a proposal to start building your itinerary.'}
              </p>
              <Button
                onClick={() => navigate(`/create-trip?trpId=${trpId}`)}
                className="mt-2 text-xs py-2.5 px-5 flex items-center gap-2"
              >
                <Edit3 className="w-4 h-4" />
                <span>{trip?.status === 'draft' ? 'Edit Draft' : 'Add Activity / Edit Plan'}</span>
              </Button>
            </div>
          ) : (
            <div className="flex flex-col gap-6 pl-4 border-l-2 border-slate-light/60 ml-4 relative my-4">
              {getCurrentDayItems().map((slot) => {
                const statusUpper = (slot.slotStatus || 'EMPTY').toUpperCase()
                const isConfirmed = statusUpper === 'CONFIRMED'
                const isInConsensus = statusUpper === 'IN_CONSENSUS'
                const isBranched = statusUpper === 'BRANCHED'
                const init = slot.initialPlan
                const displayTitle = isConfirmed ? slot.title : (init?.title || slot.title)
                const displayDescription = isConfirmed
                  ? slot.description
                  : (init?.description !== undefined ? init.description : slot.description)
                const displayCost = isConfirmed ? (slot.cost || '0.00') : (init?.cost || slot.cost || '0.00')
                const hasConfirmedUpdate =
                  isConfirmed &&
                  init &&
                  (init.title !== slot.title || String(init.cost) !== String(slot.cost))

                return (
                  <div key={slot.itmId} className="relative flex items-start gap-6 group">
                    {/* Time Indicator Marker */}
                    <div className="font-mono text-xs font-bold text-slate w-20 shrink-0 -ml-14 bg-paper pr-2 text-right">
                      {formatSlotTime(slot)}
                    </div>

                    {/* Timeline Dot */}
                    <span className="w-3 h-3 rounded-full bg-route border-2 border-card shadow-xs shrink-0 mt-1.5 -ml-7 z-10" />

                    {/* Slot Card */}
                    <div className="flex-1 bg-card border border-slate-light rounded-[12px] p-5 shadow-xs flex flex-col gap-3">
                      <div className="flex items-start justify-between gap-4">
                        <div>
                          <h3 className="font-serif text-lg font-bold text-ink">
                            {displayTitle}
                          </h3>
                          {displayDescription && (
                            <p className="font-sans text-xs text-slate mt-1">
                              {displayDescription}
                            </p>
                          )}
                          <p className="font-mono text-[11px] text-slate mt-1">
                            Est. Cost: ₹{displayCost}
                          </p>
                          {hasConfirmedUpdate && (
                            <p className="font-mono text-[11px] text-emerald-700 mt-1">
                              Confirmed update from initial plan: {init.title} (₹{init.cost})
                            </p>
                          )}
                          {isInConsensus && (
                            <p className="font-sans text-xs text-slate mt-1">
                              The group is currently reviewing activity options for this time slot.
                            </p>
                          )}
                        </div>

                        {/* PDF Design Status Tags */}
                        {isConfirmed && (
                          <span className="px-3 py-1 rounded-full text-[10px] font-mono font-bold bg-amber-100 text-amber-900 border border-amber-300 shrink-0">
                            CONFIRMED
                          </span>
                        )}
                        {isInConsensus && (
                          <span className="px-3 py-1 rounded-full text-[10px] font-mono font-bold bg-blue-100 text-blue-900 border border-blue-300 shrink-0">
                            OPEN FOR DECISION
                          </span>
                        )}
                        {isBranched && (
                          <span className="px-3 py-1 rounded-full text-[10px] font-mono font-bold bg-purple-100 text-purple-900 border border-purple-300 shrink-0">
                            RESOLVED FROM POLL
                          </span>
                        )}
                      </div>

                      {/* Actions depending on slot status */}
                      <div className="pt-2 flex flex-wrap items-center gap-3">
                        {isInConsensus && (
                          <Button
                            onClick={() => navigate(`/trips/${trpId}/branches/${slot.itmId}`)}
                            className="py-1.5 px-4 text-xs font-semibold"
                          >
                            Go to Propose &amp; Resolve &rarr;
                          </Button>
                        )}
                        <button
                          type="button"
                          onClick={() => {
                            setActiveSlot(slot)
                            setIsProposeOpen(true)
                          }}
                          className="text-xs font-mono text-route font-bold hover:underline"
                        >
                          + Propose Alternative Activity
                        </button>
                        {!isInConsensus && (
                          <button
                            type="button"
                            onClick={() => navigate(`/trips/${trpId}/branches/${slot.itmId}`)}
                            className="text-xs font-mono text-slate hover:text-ink hover:underline"
                          >
                            View in Propose &amp; Resolve &rarr;
                          </button>
                        )}
                      </div>
                    </div>
                  </div>
                )
              })}
            </div>
          )
        )}

        {/* Modals */}
        <VoteModal
          isOpen={isVoteOpen}
          onClose={() => setIsVoteOpen(false)}
          item={activeSlot}
          mode={currentMode}
          currentUserRole="owner"
        />

        <ProposeActivityModal
          isOpen={isProposeOpen}
          onClose={() => setIsProposeOpen(false)}
          trpId={trpId}
          itmId={activeSlot?.itmId}
          onSuccess={handleProposalSuccess}
        />

        {confirmAction && (
          <Modal
            isOpen={Boolean(confirmAction)}
            onClose={() => !isProcessingTripAction && setConfirmAction(null)}
            title={
              confirmAction === 'delete'
                ? `Delete "${trip?.title || 'Trip'}"?`
                : `Exit "${trip?.title || 'Trip'}"?`
            }
          >
            <div className="flex flex-col gap-4">
              <p className="font-sans text-xs text-slate leading-relaxed">
                {confirmAction === 'delete'
                  ? 'This will permanently delete this trip, itinerary, proposals, votes, chat messages, and photos for everyone. This cannot be undone.'
                  : 'You will leave this trip and return to your dashboard. If you are the owner and other members remain, ownership transfers automatically.'}
              </p>
              <div className="flex items-center justify-end gap-3 pt-1">
                <Button
                  type="button"
                  variant="secondary"
                  disabled={isProcessingTripAction}
                  onClick={() => setConfirmAction(null)}
                  className="py-2 text-xs"
                >
                  Cancel
                </Button>
                <button
                  type="button"
                  disabled={isProcessingTripAction}
                  onClick={handleConfirmTripAction}
                  className={`px-4 py-2 rounded-[8px] font-mono text-xs font-bold transition-colors ${
                    confirmAction === 'delete'
                      ? 'bg-rose-600 hover:bg-rose-700 text-white'
                      : 'bg-clay hover:opacity-90 text-card'
                  } disabled:opacity-50`}
                >
                  {isProcessingTripAction
                    ? 'Processing...'
                    : confirmAction === 'delete'
                      ? 'Delete Trip'
                      : 'Exit Trip'}
                </button>
              </div>
            </div>
          </Modal>
        )}
      </div>
    </PageWrapper>
  )
}
