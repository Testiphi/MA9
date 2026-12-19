import type { FullConfig } from '@nekosu/maa-tools'

const config: FullConfig = {
  cwd: import.meta.dirname,
  maaVersion: '5.13.1',
  maaLogDir: 'debug/maa-tools-log',
  interfacePath: 'assets/interface.json',
  check: {},
}

export default config
