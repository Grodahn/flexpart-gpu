! Focused FLEXPART 11.2 probe for issue #322: which grid column and which
! wind-field memory slot does the original get_settling sample?
! Source: settling_mod.f90:162-163 (nix=nint(xt), njy=nint(yt)) and
! settling_mod.f90:189-193 (rho/tt at memind(1)) in 11.2.
! The driver only assigns state and records the returned velocity. Every
! column/slot carries a distinct air state. Phase REF calls the routine on
! uniform fields of each state; phase OBS calls it on the heterogeneous field.
! The decoder identifies the sampled column and slot by exact equality with
! a REF value, so no settling arithmetic is reproduced here.
program settling_sampling_probe
  use com_mod, only: density, dquer, vsetaver, cunningham, ishape, memind
  use windfields_mod, only: nz, height, tt, rho
  use drydepo_mod, only: part0
  use settling_mod, only: get_settling
  implicit none
  integer, parameter :: n_positions = 4
  real, parameter :: positions(2, n_positions) = reshape( &
    [0.6, 0.4, 0.4, 0.6, 0.2, 0.2, 0.8, 0.8], [2, n_positions])
  character(len=1024) :: output_path
  integer :: out_unit, i, j, slot, pointer, p
  real :: settling, cun, fractions(1), schmidt(1), stokes(1)
  real :: state_t(0:1, 0:1, 2), state_rho(0:1, 0:1, 2)

  if (command_argument_count() /= 1) error stop 'expected output path'
  call get_command_argument(1, output_path)
  allocate(density(1), dquer(1), vsetaver(1), cunningham(1), ishape(1))
  allocate(height(2), tt(0:1,0:1,2,2), rho(0:1,0:1,2,2))
  nz = 2
  height = [0.0, 100.0]
  ishape = 0
  dquer(1) = 30.0
  density(1) = 2000.0
  call part0(dquer(1), 2.0, density(1), 1, fractions, schmidt, cun, stokes)
  vsetaver(1) = -sum(stokes * fractions)
  cunningham(1) = cun * sum(fractions)
  do slot = 1, 2
    do j = 0, 1
      do i = 0, 1
        state_t(i, j, slot) = 240.0 + 10.0 * i + 20.0 * j + 40.0 * (slot - 1)
        state_rho(i, j, slot) = 0.8 + 0.1 * i + 0.2 * j + 0.4 * (slot - 1)
      end do
    end do
  end do
  open(newunit=out_unit, file=trim(output_path), status='replace', action='write')
  write(out_unit, '(A)') 'FLEXPART_SETTLING_SAMPLING_PROBE_V1'
  memind = 1
  do slot = 1, 2
    do j = 0, 1
      do i = 0, 1
        tt = state_t(i, j, slot)
        rho = state_rho(i, j, slot)
        call get_settling(0.0, 0.0, 0.0, 1, settling)
        write(out_unit, '(A,3(1X,I0),1X,ES24.16)') 'REF', i, j, slot, settling
      end do
    end do
  end do
  do slot = 1, 2
    tt(:, :, 1, slot) = state_t(:, :, slot)
    tt(:, :, 2, slot) = state_t(:, :, slot)
    rho(:, :, 1, slot) = state_rho(:, :, slot)
    rho(:, :, 2, slot) = state_rho(:, :, slot)
  end do
  do pointer = 1, 2
    memind(1) = pointer
    memind(2) = 3 - pointer
    do p = 1, n_positions
      call get_settling(positions(1, p), positions(2, p), 0.0, 1, settling)
      write(out_unit, '(A,2(1X,F4.2),1X,I0,1X,ES24.16)') 'OBS', positions(1, p), positions(2, p), &
        pointer, settling
    end do
  end do
  close(out_unit)
end program settling_sampling_probe
