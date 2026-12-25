# Ubuntu 24.04 and newer let a program build its own sandbox only with such a profile.
# The app is made of `start.sh` and the program itself, which has to be named here.
abi <abi/4.0>,
include <tunables/global>

profile "${executable}" "/opt/${sanitizedProductName}/${executable}.bin" flags=(unconfined) {
  userns,

  include if exists <local/${executable}>
}
