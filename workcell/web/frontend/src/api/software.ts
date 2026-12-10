import { call, client, type Schemas } from './client'

export const loadSoftware = () => call(client.GET('/api/v1/system/software'))
export const loadNewestBeta = () => call(client.GET('/api/v1/system/software/beta'))
export const loadPort = () => call(client.GET('/api/v1/system/port'))

/** What an update to `release` installs, as the page names it: the newer anvil-web, else the anvil-robotics under it. */
export function newerRelease(release: Pick<Schemas['BetaRelease'], 'latest' | 'sdk_latest'>, installed: string) {
  return release.latest !== null && release.latest !== installed
    ? `anvil-web ${release.latest}`
    : `anvil-robotics ${release.sdk_latest}`
}
