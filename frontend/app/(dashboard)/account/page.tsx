'use client'

import { useProfile } from '@/hooks/use-profile'
import { ConnectAgent } from '@/components/account/connect-agent'
import { ProfileForm } from '@/components/account/profile-form'

export default function AccountPage() {
  const { profile, loading, error, mutate } = useProfile()

  if (loading) {
    return (
      <div className="mx-auto max-w-[620px]">
        <h1 className="text-[30px] font-semibold leading-[1.16] tracking-tight">Account</h1>
        <p className="mt-4 text-muted-foreground">Loading profile…</p>
      </div>
    )
  }

  if (error || !profile) {
    return (
      <div className="mx-auto max-w-[620px]">
        <h1 className="text-[30px] font-semibold leading-[1.16] tracking-tight">Account</h1>
        <p className="mt-4 text-destructive">{error || 'Failed to load profile'}</p>
      </div>
    )
  }

  return (
    <div className="mx-auto max-w-[620px]">
      <h1 className="mb-6 text-[30px] font-semibold leading-[1.16] tracking-tight">Account</h1>
      <div className="space-y-6">
        <ProfileForm profile={profile} onUpdate={mutate} />
        <ConnectAgent />
      </div>
    </div>
  )
}
