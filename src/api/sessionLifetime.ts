let sessionController = new AbortController()
export const currentSession = () => sessionController.signal
export const replaceSession = () => {
  sessionController.abort()
  sessionController = new AbortController()
}
