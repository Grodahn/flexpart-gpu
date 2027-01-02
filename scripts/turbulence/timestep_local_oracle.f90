! Direct driver of the unmodified FLEXPART 11.2 `advance` with a fixed local step (#630).
!
! A fixed arm is ctl = 0 and mintime = local step: the proposal max(int(bound*ctl), mintime) of
! advance_mod.f90:555-572 is then the step. part%idt starts each interval with it, because the arm is
! a fixed step and 11.2 would otherwise carry the length of a step above the layer.
!
! The fields change with height, place and time. `advance` does not show its local steps. As in the
! drivers of the diagnostic route and of #643, it is repeated from the same interval start with
! LSYNCTIME = the end of each local step (rows L), up to the step that leaves the layer. The complete
! interval follows (row I). Row L of the first local step contains the correction of 11.2, because the
! step then has the length LSYNCTIME.
!
! The driver contains no turbulence, boundary, interpolation or transport formula.
!
!   timestep_local_oracle <input> <output>
program timestep_local_oracle
  use par_mod, only: dp, maxrand
  use com_mod
  use point_mod, only: grid_dx => dx, grid_dy => dy, grid_xlon0 => xlon0, grid_ylat0 => ylat0
  use windfields_mod
  use interpol_mod, only: alloc_interpol
  use random_mod
  use particle_mod, only: part, particle
  use advance_mod, only: advance
  use turbulence_mod, only: hanna, sigw, h, zeta
  implicit none
  integer, parameter :: levels=4
  integer :: unit_in, unit_out, cases, arms, lanes, calls, tape_length, memory_interval, start, outer
  integer :: c, a, lane, call_index
  character(len=512) :: argument
  character(len=40) :: name
  character(len=16), allocatable :: arm(:)
  integer, allocatable :: arm_step(:), arm_substeps(:), sign0(:)
  real, allocatable :: begin(:,:), above(:,:), tape(:,:,:)
  type :: random_state
    integer :: seed, iff, inext, inextp, table(55)
  end type random_state
  type(particle) :: interval_start
  type(random_state) :: random_start

  call get_command_argument(1, argument); open(newunit=unit_in, file=trim(argument), status='old', action='read')
  call get_command_argument(2, argument); open(newunit=unit_out, file=trim(argument), status='new', action='write')
  rannumb=0.
  call prepare_grid
  read(unit_in,*) cases, arms, lanes, calls, tape_length, memory_interval, start, outer
  read(unit_in,*) height(1:levels)
  allocate(arm(arms), arm_step(arms), arm_substeps(arms))
  allocate(begin(6,lanes), sign0(lanes), above(3,lanes), tape(tape_length,calls,lanes))
  do a=1,arms
    read(unit_in,*) arm(a), arm_step(a), arm_substeps(a)
  end do
  ldirect=1; memtime(1)=0; memtime(2)=memory_interval
  do c=1,cases
    call read_case
    do a=1,arms
      ctl=0.; mintime=arm_step(a); ifine=arm_substeps(a); fine=1./real(ifine)
      do lane=1,lanes
        call set_particle(begin(1,lane), begin(2,lane), begin(3,lane), begin(4,lane), begin(5,lane), &
          begin(6,lane), sign0(lane))
        do call_index=1,calls
          call run_interval
        end do
      end do
    end do
  end do
  close(unit_out)

contains

  ! The grid of the #643 driver with one more level.
  subroutine prepare_grid
    nxmax=3; nymax=3; nx=3; ny=3; nxfield=3; nxmin1=2; nymin1=2
    nuvzmax=levels; nwzmax=levels; nzmax=levels; nuvz=levels; nwz=levels; nz=levels; nmixz=levels
    numbnests=0; xglobal=.false.; sglobal=.false.; nglobal=.false.
    lcw=.false.; lcwsum=.false.; ipin=0; loutrestart=-1; iout=1
    grid_dx=1.; grid_dy=1.; grid_xlon0=0.; grid_ylat0=0.; dxconst=1./111200.; dyconst=1./111200.
    DRYDEP=.false.; mdomainfill=0; numthreads=1; nspec=1; maxspec=1
    ! readoptions_mod.f90:645-653,786-794 for CTL >= 0.1, CBLFLAG 0, LTURBULENCE 1.
    turbswitch=.true.; cblflag=0; method=1; ifine=4; fine=1./real(ifine)
    lturbulence=1; lmesoscale_turb=.false.; lsettling=.false.
    if (log_interpol) error stop 'unexpected original configuration'
    call alloc_fixedfields
    call alloc_windfields
    call alloc_com
    call alloc_interpol
    call alloc_random(1)
    tt=280.
    allocate(part(1))
    memind(1)=1; memind(2)=2; memind(3)=1
  end subroutine prepare_grid

  subroutine read_case
    integer :: m, k, j
    real :: p_ust, p_wst, p_oli, p_h, p_tropo
    read(unit_in,*) name, p_ust, p_wst, p_oli, p_h, p_tropo
    ustar=p_ust; wstar=p_wst; oli=p_oli; hmix=p_h; tropopause=p_tropo
    do m=1,2
      do k=1,levels
        do j=0,2
          read(unit_in,*) uu(0:2,j,k,m), vv(0:2,j,k,m), ww(0:2,j,k,m), rho(0:2,j,k,m), drhodz(0:2,j,k,m)
        end do
      end do
    end do
    do lane=1,lanes
      read(unit_in,*) begin(:,lane), sign0(lane), above(:,lane)
      do call_index=1,calls
        read(unit_in,*) tape(:,call_index,lane)
      end do
    end do
  end subroutine read_case

  subroutine run_interval
    integer :: elapsed, ordinal, used
    logical :: is_above
    part(1)%idt=mintime
    interval_start=part(1)
    call save_random(random_start)
    elapsed=0; ordinal=0; used=-1
    is_above=real(part(1)%z)/hmix(0,0,1,1) > 1.      ! the regime rule of advance_mod.f90:199,208
    do while (.not.is_above .and. elapsed<outer)
      elapsed=elapsed+mintime; ordinal=ordinal+1
      call call_original(elapsed, used)
      is_above=real(part(1)%z) > hmix(0,0,1,1)       ! advance_mod.f90:628-630
      call write_state('L', ordinal, elapsed)
    end do
    if (elapsed<outer) used=ordinal*(3+ifine)        ! turbulence_mod.f90:75,184
    call call_original(outer, used)
    call write_state('I', ordinal, elapsed)
  end subroutine run_interval

  subroutine call_original(length, used)
    integer, intent(in) :: length, used
    part(1)=interval_start
    call restore_random(random_start)
    call fill_numbers(tape(:,call_index,lane), above(:,lane), used)
    lsynctime=length
    call advance(start+(call_index-1)*outer, 1, 0)
    if (part(1)%nstop) error stop 'the original stopped a particle'
  end subroutine call_original

  subroutine write_state(kind, ordinal, elapsed)
    character(len=*), intent(in) :: kind
    integer, intent(in) :: ordinal, elapsed
    real :: next_sigw
    ! The velocity scale of the next step in the layer, as in the boundary comparison of #62.
    zeta=real(part(1)%z)/h
    next_sigw=0.
    if (zeta<=1.) then
      call hanna(real(part(1)%z))
      next_sigw=sigw
    end if
    write(unit_out,'(3(a,1x),4(i0,1x),es16.9,1x,2(f16.13,1x),4(es16.9,1x),i0,1x,i0)') kind, trim(name), trim(arm(a)), &
      lane, call_index, ordinal, elapsed, part(1)%z, part(1)%xlon, part(1)%ylat, part(1)%turbvel%u, &
      part(1)%turbvel%v, part(1)%turbvel%w, next_sigw, part(1)%icbt, part(1)%idt
  end subroutine write_state

  ! The next call of advance draws its table index with this expression (advance_mod.f90:160). The
  ! prescribed numbers are repeated from there on. An index too near the end of the table is drawn
  ! again, because the original restarts at entry 1 there. The index selects no number of its own.
  subroutine fill_numbers(numbers, rest, used)
    real, intent(in) :: numbers(:), rest(3)
    integer, intent(in) :: used   ! entries that the local steps in the layer take, below 0 without an exit
    type(random_state) :: state
    integer, parameter :: window=2000   ! more than the 30 * 7 numbers of an interval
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
    if (used>=0) rannumb(cursor+used:cursor+used+2)=rest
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

end program timestep_local_oracle
