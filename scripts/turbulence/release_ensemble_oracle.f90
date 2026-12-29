! Population of the initial turbulent state in the unmodified FLEXPART 11.2 (#650).
!
! Sections of the output:
!   T  all start positions of the original Gaussian table rannumb, each once
!   E  an ensemble of init_particle calls on constant fields, one cell for each profile and height
!   P  single releases in fields that differ between grid points and analyses
!
! There is no turbulence or initialization formula here. The driver only counts and adds the numbers
! that the original used. init_particle does not return its table index. As in #635, a first pass with
! rannumb(i) = i from the same ran3 state shows it: w/sigw is the unscaled entry. The second pass uses
! the real table, and the state must have the bits of the entries at that index times sigu and sigv.
!
!   release_ensemble_oracle <input> <output>
program release_ensemble_oracle
  use par_mod, only: dp, maxrand
  use com_mod
  use point_mod, only: grid_dx => dx, grid_dy => dy, grid_xlon0 => xlon0, grid_ylat0 => ylat0
  use windfields_mod
  use interpol_mod, only: alloc_interpol
  use random_mod, only: alloc_random, dealloc_random, gasdev1, ran3, iseed1, ran3_iff, ran3_inext, ran3_inextp, ma
  use particle_mod, only: part
  use initialise_mod, only: init_particle
  use turbulence_mod, only: ust, wst, ol, h, sigu, sigv, sigw, dsigwdz, tlw
  implicit none
  integer, parameter :: interval=8192, last=33
  type record
    integer :: n=0, bins(0:last,3)=0
    real :: largest(3)=0., before(3)=0.
    real(dp) :: first(3)=0., second(3)=0., pair(3)=0., squares(3)=0., lag(3)=0.
  end type record
  type(record) :: population, sample
  integer :: unit_in, unit_out, cells, particles, regimes, rows, i, r, m
  real :: edge(0:last-1)
  real, allocatable :: cell(:,:), default_table(:), field(:,:,:,:)
  character(len=512) :: path_in, path_out

  call get_command_argument(1, path_in); open(newunit=unit_in, file=trim(path_in), status='old', action='read')
  call get_command_argument(2, path_out); open(newunit=unit_out, file=trim(path_out), status='new', action='write')
  read(unit_in,*) cells, particles, regimes, rows
  read(unit_in,'(33(z8,1x))') edge
  allocate(cell(5,cells), field(4,2,4,regimes), default_table(maxrand+2))
  do i=1,cells
    read(unit_in,'(5(z8,1x))') cell(:,i)
  end do
  do r=1,regimes
    do i=1,4
      do m=1,2
        read(unit_in,'(4(z8,1x))') field(:,m,i,r)
      end do
    end do
  end do
  call prepare_grid
  call make_default_table
  call section_table
  call section_ensemble
  call section_profile
  close(unit_out)

contains

  ! As in release_state_oracle.f90 (#635).
  subroutine prepare_grid
    nxmax=3; nymax=3; nx=3; ny=3; nxfield=3; nxmin1=2; nymin1=2
    nuvzmax=3; nwzmax=3; nzmax=3; nuvz=3; nwz=3; nz=3; nmixz=3
    numbnests=0; xglobal=.false.; sglobal=.false.; nglobal=.false.
    lcw=.false.; lcwsum=.false.; ipin=0; loutrestart=-1; iout=1
    grid_dx=1.; grid_dy=1.; grid_xlon0=0.; grid_ylat0=0.; dxconst=1./111200.; dyconst=1./111200.
    memind(1)=1; memind(2)=2; memind(3)=1; memtime(1)=0; memtime(2)=interval
    DRYDEP=.false.; mdomainfill=0; numthreads=1; nspec=1; maxspec=1; ldirect=1
    ! readoptions_mod.f90:624-653,786-794 for CTL 5, CBLFLAG 0, LTURBULENCE 1.
    turbswitch=.true.; cblflag=0; ctl=1./5.; method=1; mintime=1
    lturbulence=1; lmesoscale_turb=.false.; lsettling=.false.
    lsynctime=300; ifine=4; fine=1./4.
    if (log_interpol) error stop 'unexpected original configuration'
    call alloc_fixedfields
    call alloc_windfields
    call alloc_com
    call alloc_interpol
    call alloc_random(1)
    height(1:3)=[0., 1024., 16384.]
    uu=5.; vv=0.; ww=0.; rho=1.; drhodz=0.; tt=280.; tropopause=12000.
    allocate(part(1))
  end subroutine prepare_grid

  ! FLEXPART.f90:191,227-234.
  subroutine make_default_table
    integer :: j, idummy
    idummy=-320
    rannumb=0.
    do j=1,maxrand-1,2
      call gasdev1(idummy,rannumb(j),rannumb(j+1))
    end do
    call gasdev1(idummy,rannumb(maxrand),rannumb(maxrand-1))
    default_table=rannumb
  end subroutine make_default_table

  subroutine use_table(indices)
    logical, intent(in) :: indices
    integer :: j
    if (indices) then
      do j=1,size(rannumb)
        rannumb(j)=real(j)
      end do
    else
      rannumb=default_table
    end if
  end subroutine use_table

  subroutine new_model_start
    call dealloc_random
    call alloc_random(1)
  end subroutine new_model_start

  subroutine add(target, x)
    type(record), intent(inout) :: target
    real, intent(in) :: x(3)
    real(dp) :: y(3)
    integer :: k, low, high, middle
    y=real(x,dp)
    if (target%n>0) target%lag=target%lag+y*real(target%before,dp)
    target%n=target%n+1
    target%before=x
    target%largest=max(target%largest,abs(x))
    target%first=target%first+y
    target%second=target%second+y**2
    target%pair=target%pair+[y(1)*y(2), y(1)*y(3), y(2)*y(3)]
    target%squares=target%squares+[y(1)*y(2), y(1)*y(3), y(2)*y(3)]**2
    do k=1,3
      if (x(k)<=edge(0)) then
        low=0
      else if (x(k)>=edge(last-1)) then
        low=last
      else
        low=1; high=last
        do while (high-low>1)
          middle=(low+high)/2
          if (x(k)>=edge(middle-1)) then
            low=middle
          else
            high=middle
          end if
        end do
      end if
      target%bins(low,k)=target%bins(low,k)+1
    end do
  end subroutine add

  subroutine write_record(name, id, source)
    character(len=*), intent(in) :: name
    integer, intent(in) :: id
    type(record), intent(in) :: source
    integer :: k
    write(unit_out,'(a,2(1x,i0),3(1x,z8.8),15(1x,z16.16))') name, id, source%n, source%largest, &
      source%first, source%second, source%pair, source%squares, source%lag
    do k=1,3
      write(unit_out,'(a,2(1x,i0),34(1x,i0))') name//'B', id, k, source%bins(:,k)
    end do
  end subroutine write_record

  subroutine section_table
    integer :: j, start
    do j=1,maxrand-1
      start=j
      if (start+2>maxrand) start=1
      call add(population, default_table(start:start+2))
    end do
    write(unit_out,'(a,1x,i0)') 'M', maxrand
    call write_record('T', 0, population)
  end subroutine section_table

  subroutine section_ensemble
    integer :: c, k, total, next, start, wrong, distinct, places(64)
    integer, allocatable :: index(:), later(:)
    logical, allocatable :: used(:)
    real(dp) :: cross(3,3)
    real :: x(3), first_step(3), state(3)
    total=cells*particles
    allocate(index(total), later(total), used(maxrand))
    call use_table(.true.)
    call new_model_start
    do i=1,total
      call uniform_fields(cell(:,(i-1)/particles+1))
      call release(1._dp, 1._dp, cell(5,(i-1)/particles+1), 0)
      index(i)=nint(part(1)%turbvel%w)-2
      later(i)=next_index()
    end do
    call use_table(.false.)
    call new_model_start
    wrong=0; cross=0.; used=.false.; places=0
    do c=1,cells
      sample=record()
      call uniform_fields(cell(:,c))
      do k=1,particles
        i=(c-1)*particles+k
        call release(1._dp, 1._dp, cell(5,c), 0)
        next=next_index()
        start=index(i)
        x=rannumb(start:start+2)
        state=[x(1)*sigu, x(2)*sigv, x(3)]
        if (transfer(part(1)%turbvel%u,1)/=transfer(state(1),1) .or. transfer(part(1)%turbvel%v,1)/=transfer(state(2),1) &
          .or. transfer(part(1)%turbvel%w,1)/=transfer(state(3),1) .or. part(1)%icbt/=1 .or. next/=later(i)) wrong=wrong+1
        call add(sample, x)
        ! turbulence_mod.f90:59-80,95-106: entries 0 and 1 for u and v, then 3 for the first substep.
        first_step=0.
        if (next+3<=maxrand) first_step=[rannumb(next), rannumb(next+1), rannumb(next+3)]
        cross=cross+matmul(reshape(real(x,dp),[3,1]), reshape(real(first_step,dp),[1,3]))
        used(start)=.true.
        places((start-1)/((maxrand+63)/64)+1)=places((start-1)/((maxrand+63)/64)+1)+1
      end do
      write(unit_out,'(a,1x,i0,9(1x,z8.8))') 'G', c, cell(:,c), sigu, sigv, sigw, part(1)%turbvel%w
      call write_record('E', c, sample)
    end do
    distinct=count(used)
    write(unit_out,'(a,3(1x,i0))') 'D', total, distinct, wrong
    write(unit_out,'(a,9(1x,z16.16))') 'F', cross
    write(unit_out,'(a,64(1x,i0))') 'X', places
  end subroutine section_ensemble

  ! The draw of the first advance of the same particle (advance_mod.f90:160).
  integer function next_index()
    next_index=int(ran3(iseed1(0),0)*real(maxrand-1))+1
  end function next_index

  subroutine section_profile
    integer :: row, itime, index, seed, iff, inext, inextp, state(55), k
    real :: x, y, z
    call new_model_start
    do row=1,rows
      read(unit_in,'(i4,1x,i6,3(1x,z8))') r, itime, x, y, z
      ! Points outside the grid cell of the release have values that no correct rule reads.
      hmix=9000.; ustar=9.; wstar=9.; oli=9.
      do m=1,2
        do k=1,4
          hmix(mod(k-1,2),(k-1)/2,1,m)=field(k,m,1,r)
          ustar(mod(k-1,2),(k-1)/2,1,m)=field(k,m,2,r)
          wstar(mod(k-1,2),(k-1)/2,1,m)=field(k,m,3,r)
          oli(mod(k-1,2),(k-1)/2,1,m)=field(k,m,4,r)
        end do
      end do
      seed=iseed1(0); iff=ran3_iff(0); inext=ran3_inext(0); inextp=ran3_inextp(0); state=ma(:,0)
      call use_table(.true.)
      ! A release at 1 m is always in the layer and shows the index.
      call release(real(x,dp), real(y,dp), 1., itime)
      index=nint(part(1)%turbvel%w)-2
      iseed1(0)=seed; ran3_iff(0)=iff; ran3_inext(0)=inext; ran3_inextp(0)=inextp; ma(:,0)=state
      call use_table(.false.)
      ust=-99.; wst=-99.; ol=-99.; h=-99.; sigu=-99.; sigv=-99.; sigw=-99.; dsigwdz=-99.; tlw=-99.
      call release(real(x,dp), real(y,dp), z, itime)
      write(unit_out,'(a,3(1x,i0),18(1x,z8.8),2(1x,i0))') 'P', row, r, itime, x, y, z, ust, wst, ol, h, &
        sigu, sigv, sigw, dsigwdz, tlw, rannumb(index:index+2), &
        part(1)%turbvel%u, part(1)%turbvel%v, part(1)%turbvel%w, part(1)%icbt, part(1)%idt
    end do
  end subroutine section_profile

  subroutine uniform_fields(values)
    real, intent(in) :: values(5)
    ustar=values(1); wstar=values(2); oli=1./values(3); hmix=values(4)
  end subroutine uniform_fields

  ! A released particle. Values that init_particle must set are set wrongly here.
  subroutine release(x, y, z, itime)
    real(dp), intent(in) :: x, y
    real, intent(in) :: z
    integer, intent(in) :: itime
    part(1)%xlon=x; part(1)%ylat=y; part(1)%z=real(z,dp)
    part(1)%turbvel%u=-99.; part(1)%turbvel%v=-99.; part(1)%turbvel%w=-99.
    part(1)%mesovel%u=0.; part(1)%mesovel%v=0.; part(1)%mesovel%w=0.
    part(1)%icbt=-1_2; part(1)%idt=-99; part(1)%settling=0.
    part(1)%nstop=.false.; part(1)%alive=.true.; part(1)%tstart=itime
    part(1)%npoint=1; part(1)%nclass=1
    call init_particle(itime, 1, 0)
  end subroutine release
end program release_ensemble_oracle
