! Direct driver of the unmodified FLEXPART 11.2 vertical turbulence update (#500).
!
! Calls turbulence_mod::hanna, hanna_short and turbulence_pbl with prescribed module state and
! prescribed random numbers. It contains no turbulence formula. Meteorology is constant and no
! advection acts between the steps.
!
! turbulence_pbl returns only its last substep. Substep k is therefore observed by a call with
! ifine = k and dt = k*dtf from the same start state; dtf must stay bit-identical.
program substep_oracle
  use par_mod, only: dp
  use com_mod, only: turbswitch, cblflag, ifine, fine, rannumb
  use particle_mod, only: part, set_z
  use turbulence_mod, only: hanna, hanna_short, turbulence_pbl, ust, wst, ol, h, zeta, sigu, sigv, sigw, &
    dsigwdz, tlu, tlv, tlw
  implicit none
  integer :: unit_in, unit_out, regimes, heights, groups, i, j, g, step, lane, sub
  integer :: substeps, steps, lanes, nrand
  real :: dt, dtf, rhograd, zts
  real, allocatable :: r_ust(:), r_wst(:), r_ol(:), r_h(:), zetas(:), wp0(:), z0(:), wp(:), eta(:,:)
  real(dp), allocatable :: z(:)
  integer, allocatable :: regime(:)
  integer(kind=2), allocatable :: icbt(:)
  character(len=32) :: name
  character(len=512) :: path

  call get_command_argument(1, path); open(newunit=unit_in, file=trim(path), status='old')
  call get_command_argument(2, path); open(newunit=unit_out, file=trim(path), status='new')
  allocate(part(1))
  turbswitch=.true.; cblflag=0; rannumb=0.

  read(unit_in,*) regimes, heights, groups
  allocate(r_ust(regimes), r_wst(regimes), r_ol(regimes), r_h(regimes), zetas(heights))
  do i=1,regimes
    read(unit_in,*) r_ust(i), r_wst(i), r_ol(i), r_h(i)
  end do
  read(unit_in,*) zetas
  do i=1,regimes
    do j=1,heights
      zts=zetas(j)*r_h(i)
      call set_state(i, zts)
      call hanna(zts)
      write(unit_out,'(a,2(1x,i0),9(1x,es16.9))') 'H', i, j, zts, zeta, sigu, sigv, sigw, dsigwdz, tlu, tlv, tlw
      call set_state(i, zts)
      call hanna_short(zts)
      write(unit_out,'(a,2(1x,i0),5(1x,es16.9))') 'S', i, j, zts, zeta, sigw, dsigwdz, tlw
    end do
  end do

  do g=1,groups
    read(unit_in,*) name, substeps, steps, lanes, dt, rhograd
    allocate(regime(lanes), z0(lanes), wp0(lanes), z(lanes), wp(lanes), icbt(lanes), eta(substeps,lanes))
    do lane=1,lanes
      read(unit_in,*) regime(lane), z0(lane), wp0(lane)
      call set_state(regime(lane), z0(lane))
      call hanna(z0(lane))
      write(unit_out,'(a,1x,a,1x,i0,1x,es16.9)') 'I', trim(name), lane, sigw
    end do
    z=real(z0,dp); wp=wp0; icbt=1
    dtf=dt*(1./real(substeps))
    do step=1,steps
      read(unit_in,*) eta
      do lane=1,lanes
        do sub=1,substeps
          ifine=sub; fine=1./real(sub)
          if (real(sub)*dtf*fine.ne.dtf) error stop 'substep length is not preserved'
          rannumb(1:2)=0.; rannumb(3)=0.; rannumb(4:3+substeps)=eta(:,lane)
          part(1)%turbvel%u=0.; part(1)%turbvel%v=0.; part(1)%turbvel%w=wp(lane)
          part(1)%icbt=icbt(lane)
          call set_z(1, z(lane))
          zts=real(z(lane)); nrand=1
          call set_state(regime(lane), zts)
          call turbulence_pbl(1, nrand, real(sub)*dtf, zts, 1., rhograd, 0)
          ! sigw, tlw and dsigwdz are the values that the last substep used.
          write(unit_out,'(a,1x,a,3(1x,i0),1x,es23.16,1x,es16.9,1x,i0,3(1x,es16.9))') &
            'T', trim(name), step, lane, sub, part(1)%z, part(1)%turbvel%w, part(1)%icbt, sigw, dsigwdz, tlw
        end do
        z(lane)=part(1)%z; wp(lane)=part(1)%turbvel%w; icbt(lane)=part(1)%icbt
        ! The next step starts with hanna at the new height.
        zts=real(z(lane))
        call set_state(regime(lane), zts)
        call hanna(zts)
        write(unit_out,'(a,1x,a,2(1x,i0),1x,es16.9)') 'E', trim(name), step, lane, sigw
      end do
    end do
    deallocate(regime, z0, wp0, z, wp, icbt, eta)
  end do
  close(unit_out)

contains

  ! The state that adv_in_pbl (advance_mod.f90) hands to turbulence_pbl.
  subroutine set_state(index, height)
    integer, intent(in) :: index
    real, intent(in) :: height
    ust=r_ust(index); wst=r_wst(index); ol=r_ol(index); h=r_h(index)
    zeta=height/h
  end subroutine set_state

end program substep_oracle
