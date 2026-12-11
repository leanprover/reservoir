import { type Redirect, defineRedirectsModule } from './module'
import { rawPkgLink, pkgLink } from '../../utils/manifest'
import { loadAliases, loadPackageSummaries } from '../manifest/data'

const packages = loadPackageSummaries()
const packageAliases = loadAliases()

function findPkg(owner: string, name: string) {
  return packages.find(p => {
    return p.owner.toLowerCase() === owner.toLowerCase() &&
      p.name.toLowerCase() == name.toLowerCase()
  })
}

function oldPkgLink(pkgName: string) {
  const id = pkgName.replace('-', '--').replace('/', '-')
  return `/packages/${encodeURIComponent(id)}`
}

function indexLink(owner: string, name: string, splat: string) {
  return `/index/${encodeURIComponent(owner.toLowerCase())}/${encodeURIComponent(name.toLowerCase())}/${splat}`
}

let redirects: Redirect[] = []
for (const pkg of packages) {
  redirects.push({
    from: oldPkgLink(pkg.fullName),
    to: pkgLink(pkg),
    status: 301,
  })
}
for (const [alias, target] of Object.entries(packageAliases)) {
  const [aliasOwner, aliasName] = alias.split('/')
  const [targetOwner, targetName] = target.split('/')
  const targetPkg = findPkg(targetOwner, targetName)!
  redirects.push({
    from: rawPkgLink(aliasOwner, aliasName),
    to: pkgLink(targetPkg),
    status: 301,
  })
  redirects.push({
    from: oldPkgLink(alias),
    to: pkgLink(targetPkg),
    status: 301,
  })
  redirects.push({
    from: indexLink(aliasOwner, aliasName, '*'),
    to: indexLink(targetOwner, targetName, ':splat'),
    status: 301,
    force: true,
  })
}

export default defineRedirectsModule(redirects)
