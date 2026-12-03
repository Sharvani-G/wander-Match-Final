import React, { useState, useRef, useEffect, useCallback, useMemo } from 'react'
import { useParams } from 'react-router-dom'
import { PageWrapper } from '../components/layout/PageWrapper'
import { Button } from '../components/ui/Button'
import { Input } from '../components/ui/Input'
import { Modal } from '../components/ui/Modal'
import { FaceRegistration } from '../components/face/FaceRegistration'
import { useTripContext } from '../context/TripContext'
import { useAuthContext } from '../context/AuthContext'
import { getMemoriesBoards, getFaceStatus, uploadTripPhoto, getTrip } from '../lib/api'

export interface MemoryPhotoItem {
  id: string
  folder: string
  day: string
  title: string
  url: string
  taggedUsers?: Array<{
    usrId: string
    displayName: string
    confidence?: number
  }>
  uploadedBy?: string
}

export const MemoriesScreen: React.FC = () => {
  const { trpId = 'trp_goa_2026' } = useParams()
  const { trip, setTrip, addToast } = useTripContext()
  const { user, getToken } = useAuthContext()
  const fileInputRef = useRef<HTMLInputElement>(null)

  const INITIAL_FOLDERS = [
    'All',
    'Arrival & Resort',
    'Baga Beach & Water Sports',
    'Dudhsagar Trek & Spice Trail',
  ]

  const INITIAL_PHOTOS: MemoryPhotoItem[] = [
    {
      id: 'm1',
      folder: 'Baga Beach & Water Sports',
      day: 'Day 1',
      title: 'Group Jump at Sunset',
      url: 'https://images.unsplash.com/photo-1540555700478-4be289fbecef?auto=format&fit=crop&w=600&q=80',
    },
    {
      id: 'm2',
      folder: 'Arrival & Resort',
      day: 'Day 1',
      title: 'Poolside Sunset View',
      url: 'https://images.unsplash.com/photo-1507525428034-b723cf961d3e?auto=format&fit=crop&w=600&q=80',
    },
    {
      id: 'm3',
      folder: 'Baga Beach & Water Sports',
      day: 'Day 2',
      title: 'Seafood Platter at Shack',
      url: 'https://images.unsplash.com/photo-1537996194471-e657df975ab4?auto=format&fit=crop&w=600&q=80',
    },
    {
      id: 'm4',
      folder: 'Dudhsagar Trek & Spice Trail',
      day: 'Day 3',
      title: 'Heritage Fort Aguada View',
      url: 'https://images.unsplash.com/photo-1512343879784-a960bf40e7f2?auto=format&fit=crop&w=600&q=80',
    },
  ]

  const [activeTab, setActiveTab] = useState<'all' | 'my'>('all')
  const [selectedDay, setSelectedDay] = useState<string>('All')
  const [selectedFolder, setSelectedFolder] = useState<string>('All')

  // Persistent Folders State
  const [folders, setFolders] = useState<string[]>(() => {
    try {
      const saved = localStorage.getItem(`wm_folders_${trpId}`)
      if (saved) return JSON.parse(saved)
    } catch (e) {
      console.error('Error reading folders from localStorage', e)
    }
    return INITIAL_FOLDERS
  })

  const [selectedPhotoIds, setSelectedPhotoIds] = useState<string[]>([])
  const [isNewFolderOpen, setIsNewFolderOpen] = useState(false)
  const [newFolderName, setNewFolderName] = useState('')
  const [isFaceRegistered, setIsFaceRegistered] = useState(false)
  const [isGeneratingStory, setIsGeneratingStory] = useState(false)
  const [isStoryModalOpen, setIsStoryModalOpen] = useState(false)
  const [generatedStory, setGeneratedStory] = useState('')

  // Persistent Photos State
  const [photos, setPhotos] = useState<MemoryPhotoItem[]>(() => {
    try {
      const saved = localStorage.getItem(`wm_photos_${trpId}`)
      if (saved) return JSON.parse(saved)
    } catch (e) {
      console.error('Error reading photos from localStorage', e)
    }
    return INITIAL_PHOTOS
  })

  // Fetch real trip memories from backend on mount and when trpId changes
  const fetchMemories = useCallback(async () => {
    try {
      const data = await getMemoriesBoards(trpId, user?.usrId, getToken)
      if (data && data.boards) {
        const backendPhotos: MemoryPhotoItem[] = (data.boards.all || []).map((p: any) => ({
          id: p.phoId || p.photo_id,
          folder: p.folder || 'All',
          day: 'Day 1',
          title: p.title || 'Trip Memory',
          url: p.photoUrl && p.photoUrl.startsWith('/') ? `http://localhost:8000${p.photoUrl}` : p.photoUrl,
          taggedUsers: p.taggedUsers || [],
          uploadedBy: p.uploaderName || p.uploaderId,
        }))
        if (backendPhotos.length > 0) {
          setPhotos(backendPhotos)
        }
        const dynamicFolders = Object.keys(data.boards.folders || {})
          .filter((f) => !f.startsWith('folder:'))
        if (dynamicFolders.length > 0) {
          setFolders((prev) => Array.from(new Set(['All', ...prev, ...dynamicFolders])))
        }
      }
    } catch (e) {
      console.log('Using local cached memories', e)
    }
  }, [trpId, getToken])

  useEffect(() => {
    const checkStatus = async () => {
      const effectiveUid = user?.id || 'usr_panchami'
      try {
        const res = await getFaceStatus(effectiveUid, getToken)
        if (res && res.registered) {
          setIsFaceRegistered(true)
        }
      } catch (e) {
        // fallback
      }
    }
    checkStatus()
    fetchMemories()
    if (trpId && (!trip || trip.trpId !== trpId)) {
      getTrip(trpId, getToken)
        .then((tripData) => {
          if (tripData) setTrip(tripData)
        })
        .catch(() => {})
    }
  }, [trpId, user?.id, fetchMemories, getToken, trip, setTrip])

  // Save folders & photos to localStorage whenever they change
  React.useEffect(() => {
    try {
      localStorage.setItem(`wm_folders_${trpId}`, JSON.stringify(folders))
    } catch (e) {
      console.error('Error saving folders to localStorage', e)
    }
  }, [folders, trpId])

  React.useEffect(() => {
    try {
      localStorage.setItem(`wm_photos_${trpId}`, JSON.stringify(photos))
    } catch (e) {
      console.error('Error saving photos to localStorage', e)
    }
  }, [photos, trpId])

  const toggleSelectPhoto = (id: string) => {
    setSelectedPhotoIds((prev) =>
      prev.includes(id) ? prev.filter((i) => i !== id) : [...prev, id]
    )
  }

  const handleDownloadAll = () => {
    addToast(`Downloading all ${photos.length} high-res trip photos...`, 'success')
  }

  const handleDownloadSelected = () => {
    addToast(`Downloading ${selectedPhotoIds.length} selected photos...`, 'success')
  }

  const handleCreateFolder = (e: React.FormEvent) => {
    e.preventDefault()
    if (!newFolderName.trim()) return
    const name = newFolderName.trim()
    if (folders.includes(name)) {
      addToast('Folder already exists', 'conflict')
      return
    }
    const updatedFolders = [...folders, name]
    setFolders(updatedFolders)
    setSelectedFolder(name)
    setNewFolderName('')
    setIsNewFolderOpen(false)
    addToast(`Folder "${name}" created and saved!`, 'success')
  }

  const handleFileSelect = async (e: React.ChangeEvent<HTMLInputElement>) => {
    if (!e.target.files || e.target.files.length === 0) return
    const filesArray = Array.from(e.target.files)

    const targetFolder = selectedFolder === 'All' ? 'Arrival & Resort' : selectedFolder
    const effectiveUid = user?.id || 'usr_panchami'

    addToast(`Uploading ${filesArray.length} photo(s) to DeepFace recognition engine...`, 'info')

    for (const file of filesArray) {
      const formData = new FormData()
      formData.append('file', file)
      formData.append('trpId', trpId)
      formData.append('uploaderId', effectiveUid)
      formData.append('folder', targetFolder)
      formData.append('title', file.name.replace(/\.[^/.]+$/, ''))

      try {
        const result = await uploadTripPhoto(formData, getToken)
        const recognized = (result.taggedUsers || []).map((u: any) => u.displayName).join(', ')
        if (recognized) {
          addToast(`DeepFace matched traveler: ${recognized}!`, 'success')
        } else {
          addToast(`Uploaded photo "${file.name}" to folder "${targetFolder}"!`, 'success')
        }
      } catch (err: any) {
        console.error('Upload failed, saving locally', err)
        const reader = new FileReader()
        reader.onload = (event) => {
          const dataUrl = event.target?.result as string
          setPhotos((prev) => [
            {
              id: `m_upload_${Date.now()}`,
              folder: targetFolder,
              day: 'Day 1',
              title: file.name.replace(/\.[^/.]+$/, ''),
              url: dataUrl,
            },
            ...prev,
          ])
        }
        reader.readAsDataURL(file)
      }
    }

    await fetchMemories()
    if (fileInputRef.current) fileInputRef.current.value = ''
  }

  const triggerUpload = () => {
    fileInputRef.current?.click()
  }

  const highlights = useMemo(() => {
    const dayCounts: Record<string, number> = {}
    const folderCounts: Record<string, number> = {}
    photos.forEach((p) => {
      const d = p.day || 'Day 1'
      dayCounts[d] = (dayCounts[d] || 0) + 1
      if (p.folder && p.folder !== 'All') {
        folderCounts[p.folder] = (folderCounts[p.folder] || 0) + 1
      }
    })

    const topDayEntry = Object.entries(dayCounts).sort((a, b) => b[1] - a[1])[0]
    const topDay = topDayEntry ? topDayEntry[0] : 'Day 1'
    const topDayCount = topDayEntry ? topDayEntry[1] : 0

    const nonAllFolders = folders.filter((f) => f !== 'All')
    const topFolderEntry = Object.entries(folderCounts).sort((a, b) => b[1] - a[1])[0]
    const topFolder = topFolderEntry ? topFolderEntry[0] : (nonAllFolders[0] || 'All')
    const topFolderCount = topFolderEntry ? topFolderEntry[1] : 0

    const effectiveUid = user?.id || 'usr_panchami'
    const taggedCount = photos.filter(
      (p) => p.taggedUsers && p.taggedUsers.some((u) => u.usrId === effectiveUid)
    ).length

    return { topDay, topDayCount, topFolder, topFolderCount, taggedCount }
  }, [photos, folders, user?.id])

  const buildRealTripStory = () => {
    const title = trip?.title || 'Our Trip'
    const items = (trip?.itinerary?.items || trip?.items || []) as Array<{
      title?: string
      dayIndex?: number
    }>
    const activityNames = items
      .slice(0, 4)
      .map((it) => it.title)
      .filter(Boolean) as string[]
    const activitySummary =
      activityNames.length > 0
        ? `Key stops included ${activityNames.join(', ')}.`
        : 'Every stop brought the group closer together.'

    const dateSpan =
      trip?.startDate && trip?.endDate ? ` (${trip.startDate} to ${trip.endDate})` : ''
    const memberCount = trip?.members?.length || trip?.partySize || 0
    const groupText = memberCount > 0 ? `with all ${memberCount} travelers ` : ''
    const folderList = folders.filter((f) => f !== 'All').slice(0, 3)
    const albumText =
      folderList.length > 0 ? ` organized across ${folderList.join(', ')}` : ''

    return (
      `${title}${dateSpan} came alive ${groupText}across ${photos.length} captured memory photo(s)${albumText}. ` +
      `${activitySummary} ${highlights.topDay} stood out as the most photographed day (${highlights.topDayCount} photo(s)), ` +
      `while "${highlights.topFolder}" led the albums.`
    )
  }

  const handleGenerateStory = () => {
    setIsGeneratingStory(true)
    setTimeout(() => {
      setGeneratedStory(buildRealTripStory())
      setIsGeneratingStory(false)
      setIsStoryModalOpen(true)
      addToast('Trip story generated from your itinerary & memories!', 'success')
    }, 500)
  }

  const handleCopyStory = async () => {
    try {
      await navigator.clipboard.writeText(generatedStory)
      addToast('Trip story copied to clipboard!', 'success')
    } catch {
      addToast('Could not copy automatically — select the text to copy.', 'info')
    }
  }

  const filteredPhotos = photos.filter((p) => {
    const matchesDay = selectedDay === 'All' || p.day === selectedDay
    const matchesFolder = selectedFolder === 'All' || p.folder === selectedFolder
    if (activeTab === 'my') {
      const effectiveUid = user?.id || 'usr_panchami'
      const isTagged = p.taggedUsers && p.taggedUsers.some((u) => u.usrId === effectiveUid)
      return matchesDay && matchesFolder && (isTagged || !p.taggedUsers)
    }
    return matchesDay && matchesFolder
  })

  return (
    <PageWrapper trpId={trpId} tripTitle={trip?.title}>
      {/* Hidden File Input for uploading local gallery photos */}
      <input
        type="file"
        ref={fileInputRef}
        accept="image/*"
        multiple
        onChange={handleFileSelect}
        className="hidden"
      />

      <div className="flex flex-col gap-6 max-w-5xl mx-auto">
        {/* 1. TOP SECTION: Memory Highlights & Interactive Quick Filters */}
        <div className="bg-card border border-slate-light rounded-[12px] p-5 sm:p-6 shadow-xs flex flex-col gap-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex flex-wrap items-center gap-3">
              <h3 className="font-serif font-bold text-lg text-ink flex items-center gap-2">
                <span>✨ Memory Highlights</span>
              </h3>
              <span className="font-mono text-xs text-slate bg-paper border border-slate-light px-3 py-1 rounded-full">
                {photos.length} Photos • {Math.max(0, folders.length - 1)} Folders
              </span>
            </div>

            <Button
              variant="secondary"
              onClick={handleGenerateStory}
              disabled={isGeneratingStory}
              className="text-xs px-3.5 py-1.5 min-h-[36px]"
            >
              {isGeneratingStory ? 'Generating...' : 'Generate Trip Story ✨'}
            </Button>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
            <button
              type="button"
              onClick={() => {
                const next = selectedDay === highlights.topDay ? 'All' : highlights.topDay
                setActiveTab('all')
                setSelectedFolder('All')
                setSelectedDay(next)
              }}
              className={`text-left border rounded-[10px] px-4 py-3 flex items-center justify-between gap-2 font-sans text-xs transition-all ${
                selectedDay === highlights.topDay && activeTab === 'all'
                  ? 'bg-route/10 border-route text-ink ring-1 ring-route/40'
                  : 'bg-paper border-slate-light text-slate hover:border-route'
              }`}
            >
              <div className="flex items-center gap-2.5 min-w-0">
                <span className="text-sm shrink-0">📍</span>
                <div className="min-w-0">
                  <span className="font-semibold text-ink block truncate">
                    Most Photographed: {highlights.topDay}
                  </span>
                  <span>{highlights.topDayCount} photo(s) • Click to filter</span>
                </div>
              </div>
            </button>

            <button
              type="button"
              onClick={() => {
                const next = selectedFolder === highlights.topFolder ? 'All' : highlights.topFolder
                setActiveTab('all')
                setSelectedDay('All')
                setSelectedFolder(next)
              }}
              className={`text-left border rounded-[10px] px-4 py-3 flex items-center justify-between gap-2 font-sans text-xs transition-all ${
                selectedFolder === highlights.topFolder && highlights.topFolder !== 'All' && activeTab === 'all'
                  ? 'bg-route/10 border-route text-ink ring-1 ring-route/40'
                  : 'bg-paper border-slate-light text-slate hover:border-route'
              }`}
            >
              <div className="flex items-center gap-2.5 min-w-0">
                <span className="text-sm shrink-0">📁</span>
                <div className="min-w-0">
                  <span className="font-semibold text-ink block truncate">
                    Top Album: {highlights.topFolder}
                  </span>
                  <span>{highlights.topFolderCount} photo(s) • Click to open</span>
                </div>
              </div>
            </button>

            <button
              type="button"
              onClick={() => {
                const nextTab = activeTab === 'my' ? 'all' : 'my'
                setSelectedDay('All')
                setSelectedFolder('All')
                setActiveTab(nextTab)
              }}
              className={`text-left border rounded-[10px] px-4 py-3 flex items-center justify-between gap-2 font-sans text-xs transition-all ${
                activeTab === 'my'
                  ? 'bg-route/10 border-route text-ink ring-1 ring-route/40'
                  : 'bg-paper border-slate-light text-slate hover:border-route'
              }`}
            >
              <div className="flex items-center gap-2.5 min-w-0">
                <span className="text-sm shrink-0">👥</span>
                <div className="min-w-0">
                  <span className="font-semibold text-ink block truncate">
                    Face-Matched & Group
                  </span>
                  <span>
                    {highlights.taggedCount > 0
                      ? `${highlights.taggedCount} matched`
                      : `${photos.length} group photos`} • View My Photos
                  </span>
                </div>
              </div>
            </button>
          </div>
        </div>

        {/* 2. GALLERY SECTION */}
        <div className="bg-card border border-slate-light rounded-[12px] p-6 shadow-xs flex flex-col gap-5">
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 pb-3 border-b border-slate-light">
            <div>
              <h2 className="font-serif text-2xl font-bold text-ink">Gallery</h2>
              <p className="font-mono text-xs text-slate mt-0.5">{filteredPhotos.length} Photos displayed</p>
            </div>

            {/* Gallery Action Controls */}
            <div className="flex flex-wrap items-center gap-3">
              <Button
                variant="secondary"
                onClick={handleDownloadAll}
                className="text-xs px-3 py-1.5 min-h-[36px]"
              >
                Download All
              </Button>

              {selectedPhotoIds.length > 0 && (
                <Button
                  onClick={handleDownloadSelected}
                  className="text-xs px-3 py-1.5 min-h-[36px]"
                >
                  Download Selected ({selectedPhotoIds.length})
                </Button>
              )}

              <Button
                variant="secondary"
                onClick={() => setIsNewFolderOpen(true)}
                className="text-xs px-3 py-1.5 min-h-[36px]"
              >
                + Create Folder
              </Button>
            </div>
          </div>

          {/* Gallery Subtabs & Filters inside Gallery section */}
          <div className="flex flex-col gap-3">
            {/* All Photos / My Photos tabs */}
            <div className="flex items-center gap-6 border-b border-slate-light/60 pb-2">
              <button
                type="button"
                onClick={() => setActiveTab('all')}
                className={`font-mono text-xs font-bold pb-2 border-b-2 transition-all ${
                  activeTab === 'all'
                    ? 'border-route text-route'
                    : 'border-transparent text-slate hover:text-ink'
                }`}
              >
                All Photos
              </button>
              <button
                type="button"
                onClick={() => setActiveTab('my')}
                className={`font-mono text-xs font-bold pb-2 border-b-2 transition-all ${
                  activeTab === 'my'
                    ? 'border-route text-route'
                    : 'border-transparent text-slate hover:text-ink'
                }`}
              >
                My Photos (Face Matched)
              </button>
            </div>

            {/* Day & Folder Dropdown Filters */}
            <div className="flex flex-wrap items-center gap-4 pt-1">
              <div className="flex items-center gap-2">
                <label className="font-mono text-xs text-slate font-bold">Filter Day:</label>
                <select
                  value={selectedDay}
                  onChange={(e) => setSelectedDay(e.target.value)}
                  className="bg-paper border border-slate-light rounded-[8px] px-3 py-1.5 text-xs text-ink font-mono outline-none focus:border-route min-h-[36px]"
                >
                  {['All', 'Day 1', 'Day 2', 'Day 3', 'Day 4'].map((day) => (
                    <option key={day} value={day}>
                      {day === 'All' ? 'All Days' : day}
                    </option>
                  ))}
                </select>
              </div>

              <div className="flex items-center gap-2">
                <label className="font-mono text-xs text-slate font-bold">Filter Folder:</label>
                <select
                  value={selectedFolder}
                  onChange={(e) => setSelectedFolder(e.target.value)}
                  className="bg-paper border border-slate-light rounded-[8px] px-3 py-1.5 text-xs text-ink font-sans outline-none focus:border-route min-h-[36px]"
                >
                  {folders.map((folder) => (
                    <option key={folder} value={folder}>
                      📁 {folder === 'All' ? 'All Folders' : folder}
                    </option>
                  ))}
                </select>
              </div>
            </div>
          </div>

          {/* Face Registration prompt for My Photos */}
          {activeTab === 'my' && !isFaceRegistered && (
            <div className="p-4 bg-paper border border-slate-light rounded-[10px] my-2">
              <FaceRegistration onComplete={() => setIsFaceRegistered(true)} />
            </div>
          )}

          {/* Photo Grid & Empty State */}
          {filteredPhotos.length === 0 ? (
            /* Empty State for Newly Created or Empty Folders */
            <div className="p-10 border-2 border-dashed border-slate-light rounded-[16px] text-center flex flex-col items-center justify-center gap-4 bg-paper/30 my-4">
              <div className="w-12 h-12 rounded-full bg-paper border border-slate-light text-slate flex items-center justify-center font-mono text-xl">
                📁
              </div>
              <div>
                <h3 className="font-serif text-lg font-bold text-ink">
                  No photos attached yet
                </h3>
                <p className="font-sans text-xs text-slate mt-1 max-w-sm">
                  There are no photos in folder "{selectedFolder}". Upload photos from your gallery to add memories here!
                </p>
              </div>
              <Button onClick={triggerUpload} className="py-2 px-5 text-xs font-semibold">
                + Add Photos from Gallery
              </Button>
            </div>
          ) : (
            <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 gap-4 pt-2">
              {/* Instant + Add Photo Tile */}
              <div
                onClick={triggerUpload}
                className="aspect-square rounded-[12px] border-2 border-dashed border-route/40 hover:border-route bg-route/5 hover:bg-route/10 flex flex-col items-center justify-center text-center p-4 cursor-pointer transition-all gap-2 group"
              >
                <div className="w-10 h-10 rounded-full bg-route text-card font-mono text-xl font-bold flex items-center justify-center group-hover:scale-110 transition-transform">
                  +
                </div>
                <span className="font-sans text-xs font-bold text-route">
                  Add Photos
                </span>
                <span className="font-mono text-[10px] text-slate">
                  from Gallery
                </span>
              </div>

              {/* Render Existing Photos */}
              {filteredPhotos.map((photo) => {
                const isSelected = selectedPhotoIds.includes(photo.id)
                return (
                  <div
                    key={photo.id}
                    onClick={() => toggleSelectPhoto(photo.id)}
                    className={`relative aspect-square rounded-[12px] overflow-hidden border cursor-pointer shadow-xs group transition-all ${
                      isSelected ? 'border-route ring-2 ring-route' : 'border-slate-light hover:border-route'
                    }`}
                  >
                    <img
                      src={photo.url}
                      alt={photo.title}
                      className="w-full h-full object-cover group-hover:scale-105 transition-transform duration-300"
                    />

                    {/* Checkbox overlay */}
                    <div className="absolute top-2 right-2">
                      <div
                        className={`w-5 h-5 rounded-full border flex items-center justify-center text-[10px] font-bold ${
                          isSelected ? 'bg-route text-card border-route' : 'bg-paper/80 border-slate-light text-transparent'
                        }`}
                      >
                        ✓
                      </div>
                    </div>

                    {/* Tagged users overlay badge */}
                    {photo.taggedUsers && photo.taggedUsers.length > 0 && (
                      <div className="absolute bottom-2 left-2 right-2 bg-ink/80 backdrop-blur-xs text-card px-2 py-1 rounded-[6px] text-[10px] font-mono flex items-center gap-1.5 truncate z-10 pointer-events-none">
                        <span>👤</span>
                        <span className="truncate">
                          {photo.taggedUsers.map((u) => `${u.displayName}${u.confidence ? ` (${Math.round(u.confidence * 100)}%)` : ''}`).join(', ')}
                        </span>
                      </div>
                    )}

                    <div className="absolute inset-0 bg-ink/40 opacity-0 group-hover:opacity-100 transition-opacity p-3 flex flex-col justify-end text-card text-xs font-sans pb-8">
                      <span className="font-bold">{photo.title}</span>
                      <span className="font-mono text-[10px] text-card/80">{photo.day}</span>
                    </div>
                  </div>
                )
              })}
            </div>
          )}
        </div>

        {/* Modal: New Folder */}
        {isNewFolderOpen && (
          <Modal
            isOpen={isNewFolderOpen}
            onClose={() => setIsNewFolderOpen(false)}
            title="Create New Photo Folder"
          >
            <form onSubmit={handleCreateFolder} className="flex flex-col gap-4">
              <Input
                label="Folder Name"
                value={newFolderName}
                onChange={(e) => setNewFolderName(e.target.value)}
                placeholder="e.g. Sunset Cruise"
                required
              />
              <div className="flex gap-2 justify-end pt-2">
                <Button
                  type="button"
                  variant="secondary"
                  onClick={() => setIsNewFolderOpen(false)}
                >
                  Cancel
                </Button>
                <Button type="submit" disabled={!newFolderName.trim()}>
                  Create Folder
                </Button>
              </div>
            </form>
          </Modal>
        )}

        {/* Modal: Generated Trip Story */}
        {isStoryModalOpen && (
          <Modal
            isOpen={isStoryModalOpen}
            onClose={() => setIsStoryModalOpen(false)}
            title={`${trip?.title || 'Trip'} — AI Trip Story`}
          >
            <div className="flex flex-col gap-4">
              <p className="font-sans text-sm text-ink leading-relaxed bg-paper border border-slate-light rounded-[10px] p-4">
                {generatedStory}
              </p>
              <div className="flex flex-wrap gap-2 justify-end">
                <Button
                  type="button"
                  variant="secondary"
                  onClick={handleGenerateStory}
                  disabled={isGeneratingStory}
                  className="text-xs"
                >
                  Regenerate
                </Button>
                <Button
                  type="button"
                  variant="secondary"
                  onClick={handleCopyStory}
                  className="text-xs"
                >
                  Copy Story
                </Button>
                <Button
                  type="button"
                  onClick={() => setIsStoryModalOpen(false)}
                  className="text-xs"
                >
                  Done
                </Button>
              </div>
            </div>
          </Modal>
        )}
      </div>
    </PageWrapper>
  )
}
