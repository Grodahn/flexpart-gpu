! Direct driver of the unmodified FLEXPART 11.2 transport above the boundary layer (#643).
!
! Three sections, all of unmodified routines:
!
!   R  turbulence_mod::turbulence_above_pbl with prescribed heights, tropopause, step length and
!      random numbers. The three velocities enter with a value that no branch returns.
!   S  advance_mod::advance inside the transition band on a grid whose tropopause differs at every
!      point and in both memory fields. The displacement tells which value the original read.
!   E  advance_mod::advance over several synchronization intervals in which a particle leaves the
!      boundary layer and enters it again. The state is written before and after the step above it.
!
! `advance` does not show its local steps. As in the #630 driver, it is repeated from the same
! interval start with LSYNCTIME = the time at which each used step ends. If such a call ends above
! the mixing height at exactly its last local step, the original returns without the step above the
! boundary layer. That call shows the state at the exit (row X). The complete call follows (row A).
!
! The driver contains no turbulence, boundary or transport formula.
!
!   above_pbl_oracle <input> <output>
program above_pbl_oracle
  use par_mod, only: dp, maxrand
  use com_mod
  use point_mod, only: grid_dx => dx, grid_dy => dy, grid_xlon0 => xlon0, grid_ylat0 => ylat0
  use windfields_mod
  use interpol_mod, only: alloc_interpol
  use random_mod
  use particle_mod, only: part, particle
  use advance_mod, only: advance
  use turbulence_mod, only: turbulence_above_pbl, hanna, sigw, h, zeta
  implicit none
  integer, parameter :: memory_interval=8192   ! a power of two keeps constant fields exact in time interpolation
  integer, parameter :: numbers_per_step=7     ! turbulence_mod.f90:75,184 with ifine = 4
  integer :: unit_in, unit_out, tape_length
  character(len=512) :: argument
  type :: random_state
    integer :: seed, iff, inext, inextp, table(55)
  end type random_state

  call get_command_argument(1, argument); open(newunit=unit_in, file=trim(argument), status='old', action='read')
  call get_command_argument(2, argument); open(newunit=unit_out, file=trim(argument), status='new', action='write')
  rannumb=0.
  call section_routine
  call prepare_grid
  call section_sampling
  call section_excursion
  close(unit_out)

contains

  subroutine section_routine
    integer :: rows, i, nrand
    real :: tropop, z, dt, ux, vy, wp
    read(unit_in,*) rows
    do i=1,rows
      read(unit_in,*) tropop, z, dt, rannumb(1:3)
      nrand=1; ux=99.; vy=99.; wp=99.
      call turbulence_above_pbl(dt, nrand, ux, vy, wp, tropop, z)
      write(unit_out,'(a,1x,i0,3(1x,es16.9),1x,i0)') 'R', i, ux, vy, wp, nrand-1
    end do
  end subroutine section_routine

  ! Constant prescribed fields on the grid of the #630 driver.
  subroutine prepare_grid
    nxmax=3; nymax=3; nx=3; ny=3; nxfield=3; nxmin1=2; nymin1=2
    nuvzmax=3; nwzmax=3; nzmax=3; nuvz=3; nwz=3; nz=3; nmixz=3
    numbnests=0; xglobal=.false.; sglobal=.false.; nglobal=.false.
    lcw=.false.; lcwsum=.false.; ipin=0; loutrestart=-1; iout=1
    grid_dx=1.; grid_dy=1.; grid_xlon0=0.; grid_ylat0=0.; dxconst=1./111200.; dyconst=1./111200.
    DRYDEP=.false.; mdomainfill=0; numthreads=1; nspec=1; maxspec=1
    ! readoptions_mod.f90:645-653,786-794 for CTL >= 0.1, IFINE 4, CBLFLAG 0, LTURBULENCE 1.
    turbswitch=.true.; cblflag=0; method=1; ifine=4; fine=1./real(ifine)
    lturbulence=1; lmesoscale_turb=.false.; lsettling=.false.
    if (log_interpol) error stop 'unexpected original configuration'
    call alloc_fixedfields
    call alloc_windfields
    call alloc_com
    call alloc_interpol
    call alloc_random(1)
    height(1:3)=[0., 1024., 16384.]
    uu=0.; vv=0.; ww=0.; rho=1.; drhodz=0.; tt=280.
    allocate(part(1))
    memind(3)=1
  end subroutine prepare_grid

  subroutine section_sampling
    integer :: rows, i, m, j, itime
    real :: z0, x, y, number
    ctl=0.; mintime=300; ldirect=1; hmix=100.; ustar=0.5; wstar=0.; oli=0.
    read(unit_in,*) z0, number
    do m=1,2
      do j=0,2
        read(unit_in,*) tropopause(0:2,j,1,m)
      end do
    end do
    read(unit_in,*) rows
    do i=1,rows
      read(unit_in,*) memind(1), memind(2), ldirect, itime, x, y
      memtime(1)=0; memtime(2)=memory_interval*ldirect
      lsynctime=300*ldirect
      call set_particle(x, y, z0, 0., 0., 0., 1)
      call fill_numbers([0., 0., number])
      call advance(itime, 1, 0)
      write(unit_out,'(a,1x,i0,3(1x,es23.16),1x,i0,1x,l1)') 'S', i, part(1)%z, part(1)%xlon, part(1)%ylat, &
        part(1)%idt, part(1)%nstop
    end do
    memind(1)=1; memind(2)=2
  end subroutine section_sampling

  subroutine section_excursion
    integer :: cases, arms, c, a, i, lane, call_index, lanes, calls, direction, outer, use_arms
    real :: tropop, case_u, case_v, p_ust, p_wst, p_oli
    integer, allocatable :: arm_step(:), sign0(:)
    real, allocatable :: h_call(:), w_call(:), start(:,:), tape(:,:,:)
    character(len=16), allocatable :: arm(:)
    character(len=40) :: name
    read(unit_in,*) cases, arms, tape_length
    allocate(arm(arms), arm_step(arms))
    do a=1,arms
      read(unit_in,*) arm(a), arm_step(a)
    end do
    do c=1,cases
      read(unit_in,*) name, direction, outer, calls, lanes, use_arms, tropop, case_u, case_v, p_ust, p_wst, p_oli
      allocate(h_call(calls), w_call(calls), start(4,lanes), sign0(lanes), tape(tape_length,calls,lanes/2))
      do i=1,calls
        read(unit_in,*) h_call(i), w_call(i)
      end do
      do lane=1,lanes
        read(unit_in,*) start(:,lane), sign0(lane)
      end do
      ! Lanes 2k-1 and 2k differ only in the sign state and use the same numbers.
      do lane=1,lanes/2
        do i=1,calls
          read(unit_in,*) tape(:,i,lane)
        end do
      end do
      ldirect=direction; memtime(1)=0; memtime(2)=memory_interval*direction
      tropopause=tropop; uu=case_u; vv=case_v; ustar=p_ust; wstar=p_wst; oli=p_oli
      do a=1,use_arms
        if (arm_step(a)==0) then
          ctl=1./5.; mintime=1            ! the adaptive original with CTL 5
        else
          ctl=0.; mintime=arm_step(a)     ! the proposal max(int(bound*ctl), mintime) is the fixed step
        end if
        do lane=1,lanes
          call set_particle(1., 1., start(1,lane), start(2,lane), start(3,lane), start(4,lane), sign0(lane))
          do call_index=1,calls
            hmix=h_call(call_index); ww=w_call(call_index)
            call run_interval(trim(name)//' '//trim(arm(a)), lane, call_index, (call_index-1)*outer*direction, &
              outer, h_call(call_index), arm_step(a)==0, tape(:,call_index,(lane+1)/2))
          end do
        end do
      end do
      deallocate(h_call, w_call, start, sign0, tape)
    end do
  end subroutine section_excursion

  subroutine run_interval(label, lane, call_index, itime, outer, h_now, adaptive, numbers)
    character(len=*), intent(in) :: label
    integer, intent(in) :: lane, call_index, itime, outer
    real, intent(in) :: h_now, numbers(:)
    logical, intent(in) :: adaptive
    type(particle) :: interval_start
    type(random_state) :: random_start
    integer :: elapsed, used, ordinal
    logical :: above
    interval_start=part(1)
    call fill_numbers(numbers)
    call save_random(random_start)
    elapsed=0; ordinal=0
    above=real(part(1)%z)/h_now > 1.      ! the regime rule of advance_mod.f90:199,208
    do while (.not.above .and. elapsed<outer)
      used=min(part(1)%idt, outer-elapsed)
      elapsed=elapsed+used; ordinal=ordinal+1
      part(1)=interval_start
      call restore_random(random_start)
      lsynctime=elapsed*ldirect
      call advance(itime, 1, 0)
      if (part(1)%nstop) error stop 'the original stopped a particle'
      above=real(part(1)%z) > h_now       ! advance_mod.f90:628-630
      if (ordinal==1 .or. above .or. elapsed==outer .or. .not.adaptive) &
        call write_state('L', label, lane, call_index, ordinal, elapsed)
    end do
    if (elapsed<outer) then
      if (elapsed>0) call write_state('X', label, lane, call_index, ordinal, elapsed)
      part(1)=interval_start
      call restore_random(random_start)
      lsynctime=outer*ldirect
      call advance(itime, 1, 0)
      if (part(1)%nstop) error stop 'the original stopped a particle'
    end if
    call write_state('A', label, lane, call_index, ordinal, elapsed)
  end subroutine run_interval

  subroutine write_state(kind, label, lane, call_index, ordinal, elapsed)
    character(len=*), intent(in) :: kind, label
    integer, intent(in) :: lane, call_index, ordinal, elapsed
    real :: next_sigw
    ! The velocity scale of the next step in the layer, as in the boundary comparison of #62.
    zeta=real(part(1)%z)/h
    next_sigw=0.
    if (zeta<=1.) then
      call hanna(real(part(1)%z))
      next_sigw=sigw
    end if
    write(unit_out,'(2(a,1x),4(i0,1x),3(es23.16,1x),4(es16.9,1x),i0,1x,i0)') kind, label, lane, call_index, &
      ordinal, elapsed, part(1)%z, part(1)%xlon, part(1)%ylat, part(1)%turbvel%u, part(1)%turbvel%v, &
      part(1)%turbvel%w, next_sigw, part(1)%icbt, part(1)%idt
  end subroutine write_state

  ! The next call of advance draws its table index with this expression (advance_mod.f90:160). The
  ! prescribed numbers are repeated from there on. An index too near the end of the table is drawn
  ! again, because the original restarts at entry 1 there. The index selects no number of its own.
  subroutine fill_numbers(numbers)
    real, intent(in) :: numbers(:)
    type(random_state) :: state
    integer, parameter :: window=numbers_per_step*1000   ! more than 900 local steps of one second
    integer :: cursor, i
    do
      call save_random(state)
      cursor=int(ran3(iseed1(0),0)*real(maxrand-1))+1
      if (cursor+window<=maxrand) exit
    end do
    call restore_random(state)
    do i=0,window-1
      rannumb(cursor+i)=numbers(mod(i,size(numbers))+1)
    end do
  end subroutine fill_numbers

  subroutine save_random(state)
    type(random_state), intent(out) :: state
    state%seed=iseed1(0); state%iff=ran3_iff(0); state%inext=ran3_inext(0); state%inextp=ran3_inextp(0)
    state%table=ma(:,0)
  end subroutine save_random

  subroutine restore_random(state)
    type(random_state), intent(in) :: state
    iseed1(0)=state%seed; ran3_iff(0)=state%iff; ran3_inext(0)=state%inext; ran3_inextp(0)=state%inextp
    ma(:,0)=state%table
  end subroutine restore_random

  subroutine set_particle(x, y, z, u, v, w, icbt)
    real, intent(in) :: x, y, z, u, v, w
    integer, intent(in) :: icbt
    part(1)%xlon=real(x,dp); part(1)%ylat=real(y,dp); part(1)%z=real(z,dp)
    part(1)%turbvel%u=u; part(1)%turbvel%v=v; part(1)%turbvel%w=w
    part(1)%mesovel%u=0.; part(1)%mesovel%v=0.; part(1)%mesovel%w=0.
    part(1)%icbt=int(icbt,2); part(1)%settling=0.; part(1)%idt=mintime
    part(1)%nstop=.false.; part(1)%alive=.true.; part(1)%tstart=0
    part(1)%npoint=1; part(1)%nclass=1
  end subroutine set_particle

end program above_pbl_oracle
